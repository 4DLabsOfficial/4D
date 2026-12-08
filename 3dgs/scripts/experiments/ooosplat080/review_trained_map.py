"""Real PLY review with a robust, explicitly approximate inter-map Sim3.

Show old own-pose fit AS WELL AS both models in a shared virtual camera, so
a bad new camera cannot masquerade as a poor original model. Broad coverage
and ALL large image-observation conflicts; no training/model modifications.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import time

import numpy as np

from artifact_io import digest,save
from compare_hloc_geometry import wait_for_source
from refinement_benchmark import EXPERIMENTS,lease
from review_refinement import transform_camera,validate_visible_gpu


def center(view):
    matrix=np.asarray(view['w2c'])
    return -matrix[:3,:3].T@matrix[:3,3]


def select_views(views,evidence,samples=32):
    available={v['name']:v for v in views}
    reasons={}
    def add(name,why):
        if name in available:
            reasons.setdefault(name,set()).add(why)
    for timestamp in np.linspace(min(v['timestamp'] for v in views),max(v['timestamp'] for v in views),samples):
        add(min(views,key=lambda v:abs(v['timestamp']-timestamp))['name'],'whole_video_uniform')
    for pair in evidence['pairs']+evidence.get('candidate_only_pairs',[]):
        if pair['after']['count']>=20 and pair['after']['median_px']>10:
            for key in ('first','second'):
                add(pair[key],'all_large_sift_observation_conflicts_NOT_GT')
    return [(available[name],sorted(why)) for name,why in sorted(reasons.items(),key=lambda item:available[item[0]]['timestamp'])]


def lateral_camera(matrix,offset):
    result=np.asarray(matrix,dtype=float).copy()
    shifted=-result[:3,:3].T@result[:3,3]+result[:3,:3].T@np.array([offset,0,0])
    result[:3,3]=-result[:3,:3]@shifted
    return result


def sim3_result(result):
    # Installed PyCOLMAP returns a result dictionary despite the generated
    # docstring advertising Sim3d directly. Accept both real binding layouts.
    if isinstance(result,dict):
        if 'tgt_from_src' not in result:
            raise ValueError('Robust Sim3 result has no explicit target-from-source transform')
        result=result['tgt_from_src']
    if result is None:
        raise ValueError('No robust positive-scale camera-map alignment')
    scale_value(result)
    return result


def scale_value(transform):
    # This binding exposes scale as a one-element ndarray, not a JSON scalar.
    value=np.asarray(transform.scale)
    if value.size!=1 or not np.isfinite(value).all() or value.item()<=0:
        raise ValueError('No robust positive scalar camera-map scale')
    return float(value.item())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('training','control-completion','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    parser.add_argument('--wait-for-unit')
    parser.add_argument('--invocation')
    args=parser.parse_args()
    validate_visible_gpu(args.gpu,os.environ)
    if bool(args.wait_for_unit)!=bool(args.invocation):
        raise ValueError('Wait for an exact unit AND invocation')
    if args.wait_for_unit:
        wait_for_source(args.wait_for_unit,args.invocation)
    training=args.training.resolve(strict=True)
    destination=args.output.resolve()
    if not training.is_relative_to(EXPERIMENTS) or destination.parent!=training or destination.exists():
        raise ValueError('Use a new review directory in the completed private training attempt')
    complete=json.loads((training/'complete.json').read_text())
    control_path=args.control_completion.resolve(strict=True)
    control=json.loads(control_path.read_text())
    if not complete['production_identity_unchanged'] or complete['source']!=control['job']:
        raise ValueError('Review input is not the exact original control')
    old_cameras=Path(control['job'])/'camera-views.json'
    new_cameras=training/'job/cameras.json'
    old_views=json.loads(old_cameras.read_text())['views']
    new_views=json.loads(new_cameras.read_text())['views']
    geometry=Path(complete['geometry'])
    evidence_path=geometry/'postflight-common-observations-v1.json'
    evidence=json.loads(evidence_path.read_text())
    chosen=select_views(new_views,evidence)
    old={v['name']:v for v in old_views}
    new={v['name']:v for v in new_views}
    shared=sorted(set(old)&set(new))
    if len(shared)<3:
        raise ValueError('Not enough actual shared camera identities for Sim3 alignment')
    import pycolmap
    a,b=np.array([center(new[n]) for n in shared]),np.array([center(old[n]) for n in shared])
    threshold=.01*float(np.linalg.norm(np.percentile(b,95,axis=0)-np.percentile(b,5,axis=0)))
    if threshold<=0:
        raise ValueError('Degenerate camera centers; cannot claim shared virtual viewpoints')
    options=pycolmap.RANSACOptions(max_error=threshold,random_seed=42)
    alignment=sim3_result(pycolmap.estimate_sim3d_robust(a,b,options))
    scale,r,t=scale_value(alignment),alignment.rotation.matrix(),alignment.translation
    residual=np.linalg.norm(scale*a@r.T+t-b,axis=1)
    paths=[control_path,training/'complete.json',old_cameras,new_cameras,evidence_path]
    models=[Path(control['artifacts']['model.ply']['path']),training/'job/results/model.ply']
    paths+=models+[Path(view['path']) for view,_ in chosen]
    hashes={str(p):digest(p) for p in paths}
    if any(hashes[str(p)]!=manifest['artifacts']['model.ply']['sha256'] for p,manifest in zip(models,[control,complete])):
        raise ValueError('A PLY does not match its actual completion receipt')
    all_centers=np.array([center(v) for v in new_views])
    offset=.015*float(np.linalg.norm(np.percentile(all_centers,95,axis=0)-np.percentile(all_centers,5,axis=0)))
    with lease(args.gpu) as queued:
        destination.mkdir()
        started=time.monotonic()
        import torch
        import torch.nn.functional as F
        from gsplat import rasterization
        from PIL import Image,ImageDraw
        from plyfile import PlyData
        splats=[]
        for path in models:
            vertex=PlyData.read(path)['vertex'].data
            def tensor(names):
                data=np.stack([vertex[n] for n in names],axis=-1).astype(np.float32)
                if not np.isfinite(data).all():
                    raise ValueError('Nonfinite model parameters')
                return torch.from_numpy(data).cuda().contiguous()
            colors=tensor([f'f_dc_{i}' for i in range(3)]).unsqueeze(1)
            rest=sorted((n for n in vertex.dtype.names if n.startswith('f_rest_')),key=lambda n:int(n.rsplit('_',1)[1]))
            if rest:
                colors=torch.cat((colors,tensor(rest).reshape(len(vertex),3,-1).transpose(1,2)),dim=1)
            splats.append(dict(means=tensor(['x','y','z']),scales=tensor([f'scale_{i}' for i in range(3)]).exp(),
                quats=F.normalize(tensor([f'rot_{i}' for i in range(4)]),dim=-1),opacities=tensor(['opacity']).flatten().sigmoid(),
                colors=colors,sh_degree=math.isqrt(colors.shape[1])-1))
        def render(model,matrix,k,view):
            k=np.array(k,dtype=np.float32)
            k[0]*=952/view['width'];k[1]*=534/view['height']
            rgb,_,_=rasterization(**model,viewmats=torch.tensor(matrix,dtype=torch.float32,device='cuda')[None],
                Ks=torch.tensor(k,device='cuda')[None],width=952,height=534,packed=True,
                backgrounds=torch.ones((1,3),device='cuda'),eps2d=.3,rasterize_mode='classic')
            return Image.fromarray((rgb[0].clamp(0,1)*255).round().to(torch.uint8).cpu().numpy())
        records=[]
        with torch.inference_mode():
            for mode in ('fitted','lateral'):
                for start in range(0,len(chosen),5):
                    batch=chosen[start:start+5]
                    sheet=Image.new('RGB',(4*426,len(batch)*264),'white');draw=ImageDraw.Draw(sheet)
                    for row,(view,why) in enumerate(batch):
                        index=start+row
                        with Image.open(view['path']) as reference:
                            sheet.paste(reference.convert('RGB').resize((426,240)),(0,row*264+24))
                        draw.text((3,row*264+5),f'RGB {view["timestamp"]:.3f}s; NOT lateral GT',fill='black')
                        if view['name'] in old:
                            own=old[view['name']]
                            fitted=render(splats[0],np.asarray(own['w2c']),own['K'],own)
                            sheet.paste(fitted.resize((426,240)),(426,row*264+24))
                        draw.text((429,row*264+5),'control OWN fitted camera' if view['name'] in old else 'control: not registered',fill='black')
                        pose=np.asarray(view['w2c'])
                        if mode=='lateral':
                            pose=lateral_camera(pose,offset)
                        matrices=[transform_camera(pose,scale,r,t),pose]
                        for column,(model,matrix,label) in enumerate(zip(splats,matrices,('control','candidate')),2):
                            image=render(model,matrix,view['K'],view)
                            image.save(destination/f'{index:03d}-{mode}-{label}.png')
                            sheet.paste(image.resize((426,240)),(column*426,row*264+24))
                            draw.text((column*426+3,row*264+5),f'{label} SAME virtual view; {mode}',fill='black')
                        records.append({'name':view['name'],'timestamp':view['timestamp'],'mode':mode,'reasons':why})
                    sheet.save(destination/f'{mode}-page{start//5:02d}.jpg',quality=94)
        assert hashes=={p:digest(Path(p)) for p in hashes}
        save(destination/'review.json',{'approximate_robust_inter_map_alignment_not_ground_truth':True,
            'scale':scale,'rotation':r.tolist(),'translation':t.tolist(),'common_camera_centers':len(shared),
            'alignment_threshold_old_map_units':threshold,'alignment_inliers':int(sum(residual<=threshold)),
            'alignment_residual_median':float(np.median(residual)),'alignment_residual_p95':float(np.percentile(residual,95)),
            'views':len(chosen),'camera_shift_new_map_units':offset,'old_own_fitted_control_included':True,
            'all_large_observation_conflicts_and_uniform_coverage_included':True,'models_unchanged':True,
            'source_hashes':hashes,'queue_seconds':queued,'render_seconds':time.monotonic()-started,
            'physical_gpu':args.gpu,'pose_ground_truth':False,'novel_view_psnr_computed':False,'records':records})


if __name__=='__main__':
    main()
