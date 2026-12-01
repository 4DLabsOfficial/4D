"""Read-only third-feature audit using pinned official HLOC SP+LightGlue.

Research-only existing weights. No downloading, source DB writes, new tracks,
camera changes, reconstruction or training. Learn whether KLT/native matching
contradictions are supported by another detector before changing SfM again.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import time

import numpy as np

from artifact_io import digest, save
from motion_audit import PIXEL_CONVENTION, epipolar_errors, opencv_to_colmap, summarize
from refinement_benchmark import lease

RUNTIME = Path('/data1/axzt/toolchains/hloc-superpoint-20261110')
RUNTIME_SHA = '61521c4d1aa3267fade7084470b7829239a7a32d74cd374698b718987511c0e8'


def analysis_pixels(points_cv, view):
    factor = min(1.,640/max(view['width'],view['height']))
    width,height = round(view['width']*factor),round(view['height']*factor)
    scales = np.array([width/view['width'],height/view['height']])
    k = np.array(view['K'],dtype=float,copy=True)
    k[0] *= scales[0]
    k[1] *= scales[1]
    return opencv_to_colmap(points_cv)*scales,k


def evidence(first,second,pair,subset=None):
    result={}
    for label,a,b in [('before',pair['first'],pair['second']),('after',pair['after_first'],pair['after_second'])]:
        _,k1=analysis_pixels(np.empty((0,2)),a)
        _,k2=analysis_pixels(np.empty((0,2)),b)
        residual=epipolar_errors(first,second,k1,k2,np.array(a['w2c']),np.array(b['w2c']))
        if subset is not None and residual is not None:
            residual=residual[subset]
        result[label]=summarize(residual)
        finite=residual[np.isfinite(residual)] if residual is not None else np.empty(0)
        result[label]['fraction_within_2_analysis_px']=float(np.mean(finite<=2)) if len(finite) else None
    return result


def verified_runtime():
    if digest(RUNTIME/'runtime.json') != RUNTIME_SHA:
        raise ValueError('The existing pinned official runtime receipt changed')
    record=json.loads((RUNTIME/'runtime.json').read_text())
    for name,sha in record['files'].items():
        path=RUNTIME/name
        if path.is_symlink() or not path.resolve().is_relative_to(RUNTIME) or digest(path)!=sha:
            raise ValueError('A pinned public source/weight asset changed')
    return record


def configure_offline_hloc():
    import sys
    for directory in [RUNTIME/'python-deps',RUNTIME/'lightglue',RUNTIME/'hloc']:
        sys.path.insert(0,str(directory))
    os.environ['TORCH_HOME']=str(RUNTIME/'torch')
    import torch
    def load(url,*args,**kwargs):
        expected='https://github.com/cvg/LightGlue/releases/download/v0.1_arxiv/superpoint_lightglue.pth'
        if url != expected:
            raise ValueError('Unexpected model URL; this diagnostic must stay offline')
        return torch.load(RUNTIME/'torch/hub/checkpoints/superpoint_lightglue_v0-1_arxiv.pth',
                          map_location='cpu',weights_only=True)
    torch.hub.load_state_dict_from_url=load
    torch.set_num_threads(4)
    torch.manual_seed(42)
    if not torch.cuda.is_available() or torch.cuda.device_count()!=1:
        raise RuntimeError('The one explicitly leased GPU is not available')
    return torch


def visual_pair(path,pair,first,second):
    from PIL import Image,ImageDraw
    views=[pair['first'],pair['second']]
    row_height=30+max(round(view['height']*min(1.,640/max(view['width'],view['height']))) for view in views)
    sheet=Image.new('RGB',(1280,2*row_height),'white')
    draw=ImageDraw.Draw(sheet)
    native_first=np.asarray(pair.get('native_visual_points_first',[]),dtype=float).reshape(-1,2)
    native_second=np.asarray(pair.get('native_visual_points_second',[]),dtype=float).reshape(-1,2)
    methods=[('native verified SIFT',native_first,native_second),('official SuperPoint + LightGlue',first,second)]
    for row,(name,aa,bb) in enumerate(methods):
        for column,view in enumerate([pair['first'],pair['second']]):
            with Image.open(view['path']) as image:
                factor=min(1.,640/max(view['width'],view['height']))
                shape=(round(view['width']*factor),round(view['height']*factor))
                sheet.paste(image.convert('RGB').resize(shape),(column*640,row*row_height+30))
        draw.text((5,row*row_height+3),f"{name}; {pair['first']['timestamp']:.3f}s; green=compatible with current pose, NOT ground truth",fill='black')
        _,k1=analysis_pixels(np.empty((0,2)),pair['first'])
        _,k2=analysis_pixels(np.empty((0,2)),pair['second'])
        errors=epipolar_errors(aa,bb,k1,k2,np.array(pair['first']['w2c']),np.array(pair['second']['w2c']))
        chosen=np.linspace(0,len(aa)-1,min(80,len(aa))).astype(int)
        for index in chosen:
            # Convert corner coordinates back to display pixel centers.
            a=aa[index]-.5
            b=bb[index]-.5
            color='gold' if errors is None or not np.isfinite(errors[index]) else ('lime' if errors[index]<=2 else 'red')
            draw.line((float(a[0]),float(a[1]+row*row_height+30),float(b[0]+640),float(b[1]+row*row_height+30)),fill=color,width=1)
    sheet.save(path,quality=92)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('audit',type=Path)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],default=2)
    args=parser.parse_args()
    if os.environ.get('CUDA_VISIBLE_DEVICES') != str(args.gpu) or os.environ.get('CUDA_DEVICE_ORDER')!='PCI_BUS_ID':
        raise ValueError('Expose exactly the leased physical GPU before any Torch import')
    audit=args.audit.resolve(strict=True)
    if not audit.is_relative_to(Path('/data1/axzt/3dgs_experiments')):
        raise ValueError('Use a private data1 observation audit')
    manifest=json.loads((audit/'neural-manifest.json').read_text())
    assert manifest['all_targets_fixed_before_learned_feature_inference']
    source_hashes={**manifest['image_sha256'],**manifest['source_model_hashes']}
    assert source_hashes=={path:digest(Path(path)) for path in source_hashes}
    runtime=verified_runtime()
    destination=audit/'learned-feature-v1'
    if destination.exists():
        raise FileExistsError('Keep old feature evidence; never replay a completed probe')
    save(audit/'learned-intent-v1.json',{'time':time.time(),'gpu':args.gpu,'runtime_sha256':RUNTIME_SHA,
        'training_started':False,'model_or_database_writes':False,'weights_research_only':True})
    with lease(args.gpu) as waited:
        destination.mkdir()
        (destination/'cache').mkdir()
        os.environ['XDG_CACHE_HOME']=str(destination/'cache')
        torch=configure_offline_hloc()
        import cv2
        from hloc import extract_features,match_features
        from hloc.utils.io import get_keypoints,get_matches
        started=time.monotonic()
        pairs=manifest['pairs']
        image_root=Path(os.path.commonpath([str(Path(view['path']).parent) for pair in pairs for view in [pair['first'],pair['second']]]))
        name_to_relative={view['name']:Path(view['path']).relative_to(image_root).as_posix()
                          for pair in pairs for view in [pair['first'],pair['second']]}
        if len(set(name_to_relative.values()))!=len(name_to_relative):
            raise ValueError('Two source identities refer to the same feature name')
        feature_path=destination/'features.h5'
        match_path=destination/'matches.h5'
        pair_path=destination/'pairs.txt'
        with pair_path.open('x') as stream:
            for pair in pairs:
                stream.write(name_to_relative[pair['first']['name']]+' '+name_to_relative[pair['second']['name']]+'\n')
        fconf=copy.deepcopy(extract_features.confs['superpoint_inloc'])
        mconf=copy.deepcopy(match_features.confs['superpoint+lightglue'])
        tick=time.monotonic()
        extract_features.main(fconf,image_root,image_list=sorted(name_to_relative.values()),feature_path=feature_path,as_half=False)
        extract_seconds=time.monotonic()-tick
        tick=time.monotonic()
        match_features.main(mconf,pair_path,feature_path,matches=match_path)
        match_seconds=time.monotonic()-tick
        cv2.setNumThreads(4)
        cv2.setRNGSeed(42)
        results=[]
        for index,pair in enumerate(pairs):
            a,b=[name_to_relative[pair[key]['name']] for key in ['first','second']]
            matches,_=get_matches(match_path,a,b)
            pa,_=analysis_pixels(get_keypoints(feature_path,a)[matches[:,0]],pair['first'])
            pb,_=analysis_pixels(get_keypoints(feature_path,b)[matches[:,1]],pair['second'])
            hmask=fmask=None
            if len(pa)>=4:
                _,hmask=cv2.findHomography(pa,pb,cv2.RANSAC,2,maxIters=10000,confidence=.999)
            if len(pa)>=8:
                _,fmask=cv2.findFundamentalMat(pa,pb,cv2.FM_RANSAC,2,.999,10000)
            row={'first':pair['first']['name'],'second':pair['second']['name'],'timestamp':pair['first']['timestamp'],
                'selection_reasons':pair['selection_reasons'],'matches':len(pa),'native_and_flow':pair['observations'],
                'learned_all':evidence(pa,pb,pair),'homography_inlier_fraction':float(hmask.mean()) if hmask is not None else None,
                'fundamental_inlier_fraction':float(fmask.mean()) if fmask is not None else None,
                'learned_homography_subset':evidence(pa,pb,pair,hmask.ravel().astype(bool)) if hmask is not None else None,
                'learned_fundamental_subset':evidence(pa,pb,pair,fmask.ravel().astype(bool)) if fmask is not None else None}
            visual_pair(destination/f'pair-{index:03d}.jpg',pair,pa,pb)
            results.append(row)
        assert source_hashes=={path:digest(Path(path)) for path in source_hashes}
        verified_runtime()
        save(destination/'report.json',{'maps_and_images_unchanged':True,'feature_matches_imported':False,'training_started':False,
            'pose_ground_truth':False,'pixel_convention':PIXEL_CONVENTION,'runtime_sha256':RUNTIME_SHA,
            'runtime_commits':runtime['commits'],'feature_config':fconf,'matching_config':mconf,'feature_export_as_half':False,
            'opencv_version':cv2.__version__,'torch_version':torch.__version__,'physical_gpu':args.gpu,
            'gpu_queue_seconds':waited,'extract_seconds':extract_seconds,'match_seconds':match_seconds,
            'elapsed_active_seconds':time.monotonic()-started,'peak_gpu_allocated_bytes':torch.cuda.max_memory_allocated(),
            'pairs':results})
        print(json.dumps({'learned_audit_complete':True,'pairs':len(results),'directory':str(destination)}),flush=True)


if __name__=='__main__':
    main()
