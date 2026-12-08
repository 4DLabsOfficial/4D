"""Render completed refinement/control PLYs in shared virtual cameras.

Uniform whole-video samples plus ALL >5-degree proposal updates and the largest
center differences. A diagnostic, not independent new-view ground truth.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import time

import numpy as np

from artifact_io import digest, save
from refinement_benchmark import lease


def load(path):
    return json.loads(path.read_text())


def transform_camera(w2c, scale, rotation, translation):
    """Raw source coordinates -> verified control-native coordinates."""
    w2c = np.asarray(w2c, dtype=np.float64)
    center = -w2c[:3, :3].T @ w2c[:3, 3]
    result = np.eye(4)
    result[:3, :3] = w2c[:3, :3] @ np.asarray(rotation).T
    result[:3, 3] = -result[:3, :3] @ (scale * np.asarray(rotation) @ center + translation)
    return result


def validate_visible_gpu(gpu, environment):
    if gpu not in {1,2,3,4} or environment.get('CUDA_VISIBLE_DEVICES') != str(gpu):
        raise ValueError('Exactly the leased physical GPU must be exposed before importing Torch')


def choose_views(views, changes, center_deltas, samples=16):
    if samples < 2 or not views:
        raise ValueError('At least two broad samples and nonempty views required')
    by_name = {view['name']: view for view in views}
    if len(by_name) != len(views):
        raise ValueError('Duplicate camera identity')
    low, high = min(v['timestamp'] for v in views), max(v['timestamp'] for v in views)
    reasons = {}
    def add(name, reason):
        if name not in by_name:
            raise ValueError('Diagnostic target is not registered')
        reasons.setdefault(name, set()).add(reason)
    for timestamp in np.linspace(low, high, samples):
        add(min(views, key=lambda v: abs(v['timestamp']-timestamp))['name'], 'whole_video_uniform')
    for change in changes:
        if change.get('rotation_change_degrees', 0) > 5:
            add(change['name'], 'all_large_rotation_updates')
    for name in sorted(center_deltas, key=lambda n: -center_deltas[n])[:10]:
        add(name, 'largest_center_differences')
    return [(by_name[name], sorted(why)) for name, why in sorted(reasons.items(), key=lambda item: by_name[item[0]]['timestamp'])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--gpu', type=int, choices=[1,2,3,4], default=2)
    args = parser.parse_args()
    validate_visible_gpu(args.gpu, os.environ)
    root = args.root.resolve(strict=True)
    complete = load(root/'complete.json')
    source = Path(complete['source']).resolve(strict=True)
    identity = load(root/'source-model-identity.json')
    assert identity['all_camera_and_point_identities_verified'] and identity['all_points_checked']
    assert complete['same_rgb_as_control'] and complete['same_training_budget_as_control']
    destination = root/'visual-common-cameras-v1'
    if destination.exists():
        raise FileExistsError('Preserve previous visual evidence')
    views = load(root/'cameras-ba.json')['views']
    old_views = {v['name']: v for v in load(source/'job/cameras.json')['views']}
    scale, r, t = identity['scale'], np.array(identity['rotation']), np.array(identity['translation'])
    centers = {}
    for view in views:
        a = np.array(view['w2c'])
        old = np.array(old_views[view['name']]['w2c'])
        old_center = r.T @ (-old[:3,:3].T@old[:3,3]-t)/scale
        centers[view['name']] = float(np.linalg.norm(-a[:3,:3].T@a[:3,3]-old_center))
    chosen = choose_views(views,load(root/'localization.json')['images'],centers)
    with lease(args.gpu) as waited:
        destination.mkdir()
        started = time.monotonic()
        import torch
        import torch.nn.functional as F
        from gsplat import rasterization
        from PIL import Image, ImageDraw
        from plyfile import PlyData
        models = []
        for label, path in [('before',source/'job/results/model.ply'),('after',root/'job/results/model.ply')]:
            value = PlyData.read(path)['vertex'].data
            def tensor(names):
                values = np.stack([value[name] for name in names],axis=-1).astype(np.float32)
                assert np.isfinite(values).all()
                return torch.from_numpy(values).cuda().contiguous()
            colors = tensor([f'f_dc_{i}' for i in range(3)]).unsqueeze(1)
            rest = sorted((n for n in value.dtype.names if n.startswith('f_rest_')),key=lambda n:int(n.rsplit('_',1)[1]))
            if rest:
                colors = torch.cat((colors,tensor(rest).reshape(len(value),3,-1).transpose(1,2)),dim=1)
            models.append((label,path,digest(path),dict(means=tensor(['x','y','z']),
                scales=tensor([f'scale_{i}' for i in range(3)]).exp(),quats=F.normalize(tensor([f'rot_{i}' for i in range(4)]),dim=-1),
                opacities=tensor(['opacity']).flatten().sigmoid(),colors=colors,sh_degree=math.isqrt(colors.shape[1])-1)))
        all_centers = np.array([-np.array(v['w2c'])[:3,:3].T@np.array(v['w2c'])[:3,3] for v in views])
        offset = float(np.linalg.norm(np.percentile(all_centers,95,axis=0)-np.percentile(all_centers,5,axis=0)))*.015
        records = []
        with torch.inference_mode():
            for mode in ['fitted','lateral']:
                for page_start in range(0,len(chosen),6):
                    rows = chosen[page_start:page_start+6]
                    sheet = Image.new('RGB',(3*426,len(rows)*264),'white')
                    draw = ImageDraw.Draw(sheet)
                    for row,(view,reasons) in enumerate(rows):
                        index = page_start+row
                        with Image.open(view['path']) as image:
                            sheet.paste(image.convert('RGB').resize((426,240)),(0,row*264+24))
                        draw.text((4,row*264+6),f"RGB {view['timestamp']:.2f}s (not lateral GT)",fill='black')
                        pose = np.array(view['w2c'])
                        if mode=='lateral':
                            center = -pose[:3,:3].T@pose[:3,3]+pose[:3,:3].T@np.array([offset,0,0])
                            pose[:3,3] = -pose[:3,:3]@center
                        old_pose = transform_camera(pose,scale,r,t)
                        k = np.array(view['K'],dtype=np.float32)
                        k[0] *= 952/view['width']
                        k[1] *= 534/view['height']
                        for column,((label,path,sha,model),matrix) in enumerate(zip(models,[old_pose,pose]),1):
                            rgb,_,_ = rasterization(**model,viewmats=torch.tensor(matrix,device='cuda',dtype=torch.float32)[None],
                                Ks=torch.tensor(k,device='cuda')[None],width=952,height=534,packed=True,
                                backgrounds=torch.ones((1,3),device='cuda'),eps2d=.3,rasterize_mode='classic')
                            image = Image.fromarray((rgb[0].clamp(0,1)*255).round().to(torch.uint8).cpu().numpy())
                            image.save(destination/f'{index:03d}-{mode}-{label}.png')
                            sheet.paste(image.resize((426,240)),(column*426,row*264+24))
                            draw.text((column*426+4,row*264+6),f'{label}; shared virtual camera',fill='black')
                        records.append({'name':view['name'],'timestamp':view['timestamp'],'mode':mode,'selection_reasons':reasons})
                    sheet.save(destination/f'{mode}-page{page_start//6:02d}.jpg',quality=95)
        assert all(digest(path)==sha for _,path,sha,_ in models)
        save(destination/'review.json',{'shared_virtual_camera':True,'source_native_gauge':identity,
            'models_unmodified':True,'pose_ground_truth':False,'novel_view_psnr_computed':False,'physical_gpu':args.gpu,
            'gpu_queue_seconds':waited,'render_seconds':time.monotonic()-started,'views':len(chosen),'records':records,
            'model_hashes':{label:sha for label,_,sha,_ in models}})
        print(json.dumps({'review_complete':True,'views':len(chosen),'directory':str(destination)}))


if __name__=='__main__':
    main()
