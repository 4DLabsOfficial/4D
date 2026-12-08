"""Independent official HLOC localization against a frozen reference map.

Queries never contribute landmarks used by later queries. Keep the completed
original camera reference, reuse the exact cached learned 2D observations,
then run official fixed-pose triangulation/point BA in a new private attempt.
This is a known-map localization experiment, not Nerfstudio's default SfM.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import numpy as np

from artifact_io import digest,save
from auxiliary_feature_map import distinct_support,fixed_model_audit,reprojection_errors
from global_viewgraph_benchmark import snapshot_database,table_fingerprints
from learned_observation_audit import RUNTIME,verified_runtime
from learned_seed_mapper import frozen_reference_commands,native_option_preflight
from post_ba_cleanup import official_filter
from refinement_benchmark import EXPERIMENTS,lease,production_identity,status,validate_source_state
from seeded_mapper_benchmark import command_options,final_commands,model_stats,seed_feature_identity,worker_ba


def query_neighbors(order,reference_names,pairs):
    if len(order)!=len(set(order)) or not reference_names<=set(order):
        raise ValueError('Reference and query inventories must share an explicit full source axis')
    result={name:set() for name in order if name not in reference_names}
    for a,b in pairs:
        if a in result and b in reference_names:result[a].add(b)
        if b in result and a in reference_names:result[b].add(a)
    return result


def native_pose_limits(pycolmap):
    mapper=pycolmap.IncrementalPipelineOptions().get_mapper()
    return {'max_error':mapper.abs_pose_max_error,
            'min_inliers':mapper.abs_pose_min_num_inliers,
            'min_ratio':mapper.abs_pose_min_inlier_ratio}


def main():
    import pycolmap
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('reference-attempt','runtime-repo','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--source-unit',required=True)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    args=parser.parse_args()
    source=args.reference_attempt.resolve(strict=True);root=args.output.resolve()
    if source.parent!=EXPERIMENTS or root.parent!=EXPERIMENTS or root.exists():
        raise ValueError('Use a NEW private data1 attempt')
    if os.environ.get('CUDA_VISIBLE_DEVICES')!=str(args.gpu):
        raise ValueError('Expose only the explicitly leased physical GPU')
    raw=subprocess.check_output(['systemctl','--user','show',args.source_unit,
        '-p','LoadState','-p','MainPID','-p','ActiveState','-p','Result'],text=True)
    validate_source_state(dict(line.split('=',1) for line in raw.splitlines() if '=' in line))
    completed=json.loads((source/'complete.json').read_text())
    old_intent=json.loads((source/'intent.json').read_text())
    inputs=json.loads((source/'input-identity.json').read_text())
    if not completed['production_identity_unchanged'] or (source/'failure.json').exists() or not old_intent['fixed_reference_map']:
        raise ValueError('Expected a completed, explicitly frozen full reference')
    verified_runtime()
    for p in (RUNTIME/'python-deps',RUNTIME/'hloc'):sys.path.insert(0,str(p))
    from hloc.localize_sfm import QueryLocalizer,pose_from_cluster,do_covisibility_clustering
    from hloc.utils.io import get_keypoints
    reference=pycolmap.Reconstruction(source/'learned-seed')
    initial=pycolmap.Reconstruction(source/'pose-only-reference')
    fixed_model_audit(initial,reference)
    refs={im.name:im for im in reference.images.values() if im.has_pose}
    reference_ids={im.image_id for im in refs.values()}
    if any(e.image_id not in reference_ids for p in reference.points3D.values() for e in p.track.elements):
        raise ValueError('A query leaked into the frozen reference landmarks')
    aliases=inputs['learned_image_name_by_model_image']
    features,matches=Path(inputs['feature_cache_path']),Path(inputs['match_cache_path'])
    paths=[source/'complete.json',source/'intent.json',source/'input-identity.json',source/'database.db',
           features,matches,*sorted((source/'learned-seed').glob('*.bin')),*sorted((source/'pose-only-reference').glob('*.bin'))]
    hashes={**inputs['source_hashes'],**{str(p):digest(p) for p in paths}}
    if hashes!={p:digest(Path(p)) for p in hashes}:raise ValueError('Reference inputs changed')
    with sqlite3.connect((source/'database.db').as_uri()+'?mode=ro',uri=True) as db:
        ids={name:(i,cid) for i,name,cid in db.execute('SELECT image_id,name,camera_id FROM images')}
        reverse={i:name for name,(i,_) in ids.items()}
        pairs=[(reverse[p//2147483647],reverse[p%2147483647]) for p, in db.execute('SELECT pair_id FROM matches WHERE rows>0')]
    neighbors=query_neighbors(inputs['ordered_images'],set(refs),pairs)
    for name,image in refs.items():
        expected=get_keypoints(features,aliases[name])+.5
        actual=np.asarray([p.xy for p in image.points2D]).reshape(-1,2)
        if actual.shape!=expected.shape or not np.allclose(actual,expected,rtol=0,atol=1e-3):
            raise ValueError('Frozen 3D tracks index another 2D detector axis')
    # HLOC cache names are aliases. Rename only this in-memory localizer copy;
    # ID/pose/point rows remain identical. Exported scene names stay canonical.
    alias_reference=pycolmap.Reconstruction(source/'learned-seed')
    for image in alias_reference.images.values():image.name=aliases[image.name]
    limits=native_pose_limits(pycolmap)
    localizer=QueryLocalizer(alias_reference,{'estimation':{'ransac':{'max_error':limits['max_error'],'random_seed':42}},
        'refinement':{'refine_focal_length':False,'refine_extra_params':False}})
    before=production_identity();root.mkdir()
    for name in ('tmp','combined-poses','triangulated','final-ba','sfm','xdg/cache','xdg/config','xdg/data'):(root/name).mkdir(parents=True)
    snapshot=snapshot_database(source/'database.db',root/'database.db')
    shutil.copy2(source/'experimental-ba-config.json',root/'experimental-ba-config.json')
    save(root/'input-identity.json',{**inputs,'source_hashes':hashes})
    save(root/'intent.json',{**old_intent,'time':time.time(),'localization_reference_attempt':str(source),
        'queries_do_not_extend_reference_map':True,'gpu':args.gpu,
        'source_code_sha256':{p.name:digest(p) for p in Path(__file__).parent.glob('*.py')}})
    combined=pycolmap.Reconstruction()
    for camera in initial.cameras.values():combined.add_camera(copy.deepcopy(camera))
    for rig in initial.rigs.values():combined.add_rig(copy.deepcopy(rig))
    for image in initial.images.values():
        clean=pycolmap.Image(name=image.name,camera_id=image.camera_id,image_id=image.image_id)
        combined.add_image_with_trivial_frame(clean,image.cam_from_world())
    timings={};tick=time.monotonic();rows=[]
    try:
        status(root,'independent-known-map-query-localization')
        for name,neighbor_names in neighbors.items():
            ref_ids=sorted(refs[n].image_id for n in neighbor_names)
            clusters=do_covisibility_clustering(ref_ids,alias_reference) if ref_ids else []
            attempts=[];best=None
            for group in clusters:
                camera=copy.deepcopy(next(iter(initial.cameras.values())))
                ret,log=pose_from_cluster(localizer,aliases[name],camera,group,features,matches)
                if not np.array_equal(camera.params,next(iter(initial.cameras.values())).params):
                    raise ValueError('Localization unexpectedly changed shared reference calibration')
                if ret is None:continue
                proposed=np.eye(4);proposed[:3]=ret['cam_from_world'].matrix()
                point_ids=np.asarray(log['points3D_ids']);uv_ids=np.asarray(log['keypoint_index_to_db'][0])
                xyz=np.asarray([alias_reference.points3D[int(i)].xyz for i in point_ids])
                errors=reprojection_errors(log['keypoints_query'],xyz,camera,proposed)
                support=distinct_support(uv_ids,point_ids,np.asarray(ret['inlier_mask'])&(errors<=limits['max_error']))
                count=len(set(uv_ids.tolist()))
                passed=len(support)>=limits['min_inliers'] and len(support)/max(count,1)>=limits['min_ratio']
                attempt={'references':group,'distinct_support':len(support),'distinct_query_features':count,
                         'passes_native_pose_limits':passed,'pose':proposed.tolist()}
                attempts.append(attempt)
                if passed and (best is None or len(support)>best['distinct_support']):best=attempt
            if best:
                identifier,cid=ids[name]
                combined.add_image_with_trivial_frame(pycolmap.Image(name=name,camera_id=cid,image_id=identifier),
                    pycolmap.Rigid3d(np.asarray(best['pose'])[:3]))
            rows.append({'name':name,'best':best,'attempts':attempts})
        timings['query_localization']=time.monotonic()-tick
        save(root/'query-localization.json',{'limits_from_native_mapper':limits,'queries':rows,
            'reference_camera_count':len(refs),'reference_landmarks':len(reference.points3D),
            'queries_used_to_build_reference_landmarks':False})
        combined.write(root/'combined-poses')
        runtime=args.runtime_repo.resolve(strict=True);sys.path.insert(0,str(runtime/'scripts'))
        from ooosplat_060_runtime import configuration
        from ooosplat_engine import verify_colmap
        engines=verify_colmap(configuration({}))
        originals=command_options(engines['binary'],root/'database.db','unused',root/'combined-poses',root/'unused')
        image_root=Path(inputs['observation_project_path'])/'work/colmap_frames'
        _,finals=frozen_reference_commands(originals,final_commands(engines['binary'],root/'database.db',image_root,
            root/'combined-poses',root/'triangulated',root/'final-ba'))
        help_env=os.environ.copy();help_env['LD_LIBRARY_PATH']=engines['library_path']
        native_option_preflight(engines['binary'],finals,help_env,root/'native-option-preflight.json')
        with lease(args.gpu) as waited:
            for phase,argv in zip(('triangulation','global-ba'),finals):
                status(root,phase)
                timings[phase]=worker_ba(root,argv,root/'database.db',runtime,args.gpu,phase=phase,ba_config=root/'experimental-ba-config.json')
        model=pycolmap.Reconstruction(root/'final-ba');filter_report=official_filter(model,pycolmap)
        source_view=SimpleNamespace(images={i:model.images[i] for i in initial.images},cameras=model.cameras)
        save(root/'final-fixed-reference-audit.json',fixed_model_audit(initial,source_view))
        if not model_stats(model)['finite_usable']:raise ValueError('Invalid localized scene')
        model.write(root/'sfm')
        save(root/'report.json',{'input_images':len(inputs['ordered_images']),**model_stats(model),
            'registered_names':sorted(im.name for im in model.images.values() if im.has_pose),
            'source_geometry_imported':True,'main_seed_reused':False,'source_full_reference_reused':True,
            'reference_poses_fixed':True,'queries_do_not_extend_reference_map':True,
            'phase_seconds':timings,'cleanup':filter_report,'full_training':False,
            'visual_quality_accepted':None,'summary':model.summary()})
        with sqlite3.connect((root/'database.db').as_uri()+'?mode=ro',uri=True) as db:
            if table_fingerprints(db)!=snapshot:raise ValueError('Native solver altered input observations')
        if hashes!={p:digest(Path(p)) for p in hashes}:raise ValueError('An original source changed')
        after=production_identity()
        save(root/'complete.json',{'time':time.time(),'elapsed_active_seconds':time.monotonic()-tick-waited,
            'queue_seconds':waited,'existing_feature_matching_and_reference_triangulation_reused':True,
            'production_before':before,'production_after':after,'production_identity_unchanged':before==after})
        status(root,'completed')
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':main()
