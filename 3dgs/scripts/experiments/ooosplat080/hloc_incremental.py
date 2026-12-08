"""Controlled indoor SfM experiment using upstream HLOC incremental mapping.

Reuse only selected original RGB and candidate PAIR NAMES from a completed
source. Recompute features, matching, geometric verification, calibration,
poses and landmarks in a new database. No auxiliary/source pose is imported.
Research-only existing SuperPoint weights; production remains untouched.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import sqlite3
import time

from artifact_io import digest, save
from auxiliary_feature_map import candidate_pairs
from learned_observation_audit import configure_offline_hloc, verified_runtime, RUNTIME_SHA
from refinement_benchmark import EXPERIMENTS, lease, production_identity


def mapper_options():
    # No geometry/inlier thresholds changed. This is the explicit convergence
    # setting from Nerfstudio's COLMAP route, not its HLOC default invocation.
    return {'num_threads':8,'random_seed':42,'ba_global_function_tolerance':1e-6}


def upstream_reconstruction(reconstruction, pycolmap, destination, images, pairs, features, matches, names):
    # Upstream intentionally unlinks database/model files. Never pass old dirs.
    if destination.exists():
        raise FileExistsError('Preserve completed or failed maps; use a NEW directory')
    return reconstruction.main(destination,images,pairs,features,matches,
        camera_mode=pycolmap.CameraMode.SINGLE,image_list=names,
        image_options={'camera_model':'SIMPLE_RADIAL'},mapper_options=mapper_options(),
        skip_geometric_verification=False,verbose=True)


def worker(source,root):
    import numpy as np
    import pycolmap
    from PIL import Image
    from hloc import extract_features,match_features,reconstruction
    native=json.loads((source/'native-result.json').read_text())
    complete=json.loads((source/'complete.json').read_text())
    if complete['native']!=native:
        raise ValueError('Completed source receipt does not bind actual source result')
    project=Path(native['projectPath']).resolve(strict=True)
    if not project.is_relative_to(source):
        raise ValueError('Use only images in the explicitly completed source experiment')
    images=project/'work/colmap_frames'
    database=project/'work/colmap/database.db'
    order_path=source/'motion-audit-source-order.json'
    order=json.loads(order_path.read_text())
    with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        names=dict(db.execute('SELECT image_id,name FROM images'))
        if set(names.values())!=set(order) or len(order)!=native['inputImages']:
            raise ValueError('Source prepared inventory differs from its candidate graph')
        candidates=[(names[p//2147483647],names[p%2147483647])
                    for p, in db.execute('SELECT pair_id FROM two_view_geometries WHERE rows>0')]
    paths=[database,order_path,source/'complete.json',source/'native-result.json',*[images/name for name in order]]
    hashes={str(p):digest(p) for p in paths}
    dimensions=set()
    for name in order:
        p=images/name
        if not p.resolve(strict=True).is_relative_to(project):
            raise ValueError('Source RGB path escapes completed project')
        with Image.open(p) as image:
            dimensions.add(image.size)
    if len(dimensions)!=1:
        raise ValueError('Controlled shared-intrinsics experiment needs one raw pixel size')
    pairs=candidate_pairs(order,set(order),candidates)
    save(root/'input-identity.json',{'original_rgb_sha256':{n:hashes[str(images/n)] for n in order},
        'source_hashes':hashes,'source_database_read_only':True,'candidate_pair_names_reused':True,
        'old_features_matches_calibration_poses_points_imported':False,
        'ordered_images':order,'image_dimensions':list(next(iter(dimensions))), 'pair_count':len(pairs)})
    pair_path=root/'pairs.txt'
    with pair_path.open('x') as stream:
        stream.write(''.join(f'{a} {b}\n' for a,b in pairs))
    features,matches=root/'features.h5',root/'matches.h5'
    times={}
    def execute(phase,function):
        pending=root/'status.next.json'
        pending.write_text(json.dumps({'phase':phase,'time':time.time()}))
        pending.replace(root/'status.json')
        start=time.monotonic()
        result=function()
        times[phase]=time.monotonic()-start
        return result
    fconf=copy.deepcopy(extract_features.confs['superpoint_inloc'])
    mconf=copy.deepcopy(match_features.confs['superpoint+lightglue'])
    execute('official-superpoint',lambda:extract_features.main(fconf,images,image_list=order,feature_path=features,as_half=False))
    execute('official-lightglue',lambda:match_features.main(mconf,pair_path,features,matches=matches))
    model=execute('official-incremental-reconstruction',lambda:upstream_reconstruction(
        reconstruction,pycolmap,root/'sfm',images,pair_path,features,matches,order))
    if model is None or model.num_reg_images()<2 or len(model.points3D)==0:
        raise RuntimeError('Official incremental reconstruction returned no usable model')
    registered=[im for im in model.images.values() if im.has_pose]
    cameras={str(i):{'model':str(cam.model),'width':cam.width,'height':cam.height,'params':cam.params.tolist()}
             for i,cam in model.cameras.items()}
    if len(cameras)!=1 or not all(np.isfinite(cam.params).all() for cam in model.cameras.values()):
        raise ValueError('Shared-camera identity or finite calibration lost')
    for image in registered:
        if not np.isfinite(image.cam_from_world().matrix()).all():
            raise ValueError('Nonfinite reconstructed pose')
    if not all(np.isfinite(p.xyz).all() for p in model.points3D.values()):
        raise ValueError('Nonfinite reconstructed landmark')
    assert hashes=={p:digest(Path(p)) for p in hashes}
    save(root/'report.json',{'input_images':len(order),'registered_images':model.num_reg_images(),
        'registered_names':sorted(im.name for im in registered),'points3D':len(model.points3D),
        'cameras':cameras,'phase_seconds':times,'feature_config':fconf,'matcher_config':mconf,
        'feature_export_as_half':False,'mapper_options':mapper_options(),
        'candidate_pair_names_reused':True,'source_rgb_and_database_unchanged':True,
        'source_geometry_imported':False,'source_frames_removed':False,'full_training':False,
        'visual_quality_accepted':None,'summary':model.summary()})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],default=2)
    args=parser.parse_args()
    source,root=args.source.resolve(strict=True),args.output.resolve()
    if not source.is_relative_to(EXPERIMENTS) or root.parent!=EXPERIMENTS or root.exists():
        raise ValueError('Use a NEW private data1 experiment, never replay a case')
    if os.environ.get('CUDA_VISIBLE_DEVICES')!=str(args.gpu) or os.environ.get('CUDA_DEVICE_ORDER')!='PCI_BUS_ID':
        raise ValueError('Expose only the explicitly leased physical GPU')
    verified_runtime()
    root.mkdir()
    before=production_identity()
    save(root/'intent.json',{'source':str(source),'output':str(root),'gpu':args.gpu,'time':time.time(),
        'runtime_sha256':RUNTIME_SHA,'research_only_weights':True,'full_training':False,
        'source_code_sha256':{p.name:digest(p) for p in Path(__file__).parent.glob('*.py')}})
    tick=time.monotonic()
    try:
        with lease(args.gpu) as waited:
            (root/'cache').mkdir()
            os.environ['XDG_CACHE_HOME']=str(root/'cache')
            torch=configure_offline_hloc()
            worker(source,root)
            peak=torch.cuda.max_memory_allocated()
        verified_runtime()
        after=production_identity()
        save(root/'complete.json',{'time':time.time(),'production_before':before,'production_after':after,
            'production_identity_unchanged':before==after,'queue_seconds':waited,
            'elapsed_active_seconds':time.monotonic()-tick-waited,'peak_gpu_allocated_bytes':peak})
        print(json.dumps({'hloc_incremental_complete':True,'root':str(root)}),flush=True)
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    main()
