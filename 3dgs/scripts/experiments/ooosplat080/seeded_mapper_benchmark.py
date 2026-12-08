"""Private all-frame continuation of a verified native main-map seed.

Same original RGB, full SIFT database, main-map initialization and upstream
0.6 BA selector as the completed online-algorithm control. Replace remaining
image_registrator with official mapper --input_path so it can grow tracks.
Retain the control's clear-points triangulation and final BA. No frame gates,
SP row mixing, re-extraction, source mutation or platform/API calls.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time

import numpy as np

from artifact_io import digest,save
from global_viewgraph_benchmark import snapshot_database,table_fingerprints
from refinement_benchmark import EXPERIMENTS,lease,production_identity,status

CODE=Path(__file__).resolve().parent


def seed_feature_identity(seed,db):
    """Model point2D rows must refer to EXACT full-database feature indices."""
    for identifier,image in seed.images.items():
        row=db.execute('SELECT name,camera_id FROM images WHERE image_id=?',(identifier,)).fetchone()
        if row!=(image.name,image.camera_id):
            raise ValueError('Seed image ID/name/calibration group differs from full DB')
        n,cols,data=db.execute('SELECT rows,cols,data FROM keypoints WHERE image_id=?',(identifier,)).fetchone()
        xy=np.frombuffer(data,dtype='<f4').reshape(n,cols)[:,:2]
        actual=np.asarray([point.xy for point in image.points2D]).reshape(-1,2)
        if actual.shape!=xy.shape or not np.array_equal(actual,xy):
            raise ValueError('Seed 3D tracks index a different feature axis')
    return {'all_seed_image_ids_names_cameras_and_feature_rows_verified':True,'seed_registered_images':seed.num_reg_images()}


def command_options(binary,database,images,seed,output):
    return [str(binary),'mapper','--database_path',str(database),'--image_path',str(images),
        '--input_path',str(seed),'--output_path',str(output),'--Mapper.fix_existing_frames','0',
        '--Mapper.num_threads','8','--Mapper.random_seed','42',
        '--Mapper.ba_global_function_tolerance','0.0']


def final_commands(binary,database,images,extended,triangulated,final):
    # These non-backend options are exactly the completed control's receipt.
    return [[str(binary),'point_triangulator','--database_path',str(database),'--image_path',str(images),
             '--input_path',str(extended),'--output_path',str(triangulated),'--clear_points','1',
             '--refine_intrinsics','0','--Mapper.num_threads','8',
             '--Mapper.ba_global_function_tolerance','0.0','--Mapper.tri_ignore_two_view_tracks','1'],
            [str(binary),'bundle_adjuster','--input_path',str(triangulated),'--output_path',str(final),
             '--BundleAdjustmentCeres.function_tolerance','0.0']]


def frame_reference(reference,feature_source):
    """Original-frame names -> real PTS/learned names via actual native mapping.

    Only image identity/timing is reused from rejected geometric experiments.
    No coordinate, pose, point or detector row is transferred to the seed DB.
    """
    native=json.loads((reference/'native-result.json').read_text())
    project=Path(native['projectPath']).resolve(strict=True)
    inventory=json.loads((reference/'inputs/frame-inventory.json').read_text())
    plan=json.loads((reference/'inputs/selection-plan.json').read_text())
    timeline=json.loads((reference/'job/cameras.json').read_text())
    checkpoints=json.loads((project/'state.json').read_text())['inputs']['sources']
    source=[item for item in checkpoints if item['id']=='video-frames']
    if len(source)!=1:
        raise ValueError('Ambiguous raw-frame identity reference')
    source=source[0]
    if len(source['names'])!=len(inventory) or len(source['originals'])!=len(inventory):
        raise ValueError('Reference original/alias mapping is incomplete')
    by_original={row['name']:row for row in inventory}
    aliases={Path(original).name:name for name,original in zip(source['names'],source['originals'])}
    if len(aliases)!=len(inventory) or set(aliases)!=set(by_original):
        raise ValueError('Reference mapping is not a bijection of original source frames')
    if plan['selected_source_indices']!=[row['source_frame_index'] for row in inventory]:
        raise ValueError('Original decoded frame indices differ from the selection plan')
    timestamps={name:timeline['frame_timestamps'][alias] for name,alias in aliases.items()}
    names=sorted(by_original)
    if any(timestamps[b]<=timestamps[a] for a,b in zip(names,names[1:])):
        raise ValueError('Real video frame times are not strictly increasing')
    inspected=[reference/'native-result.json',reference/'intent.json',reference/'complete.json',
        reference/'inputs/frame-inventory.json',reference/'inputs/selection-plan.json',
        reference/'job/cameras.json',project/'state.json']
    feature_fields={}
    if feature_source is not None:
        completed=json.loads((feature_source/'complete.json').read_text())
        features=json.loads((feature_source/'input-identity.json').read_text())
        if not completed['production_identity_unchanged'] or any(features['original_rgb_sha256'].get(aliases[n])!=by_original[n]['sha256'] for n in names):
            raise ValueError('Independent learned observations are not the same raw RGB')
        inspected += [feature_source/'complete.json',feature_source/'input-identity.json',
            feature_source/'features.h5',feature_source/'matches.h5',feature_source/'sfm/database.db']
        feature_fields={'feature_cache_path':str(feature_source/'features.h5'),
            'match_cache_path':str(feature_source/'matches.h5'),
            'learned_observation_database':str(feature_source/'sfm/database.db'),
            'learned_image_name_by_model_image':aliases,'learned_features_used_for_candidate_mapping':False}
    return by_original,timestamps,plan['source_sha256'],timeline['duration'],inspected,feature_fields


def model_stats(model):
    valid=model.num_reg_images()>=2 and len(model.points3D)>0
    valid=valid and all(np.isfinite(p.xyz).all() for p in model.points3D.values())
    valid=valid and all(np.isfinite(im.cam_from_world().matrix()).all() for im in model.images.values() if im.has_pose)
    valid=valid and all(np.isfinite(c.params).all() and c.width>0 and c.height>0 and c.params[0]>0 for c in model.cameras.values())
    return {'registered_images':model.num_reg_images(),'points3D':len(model.points3D),'finite_usable':bool(valid)}


def model_directories(root):
    # mapper --input_path writes directly into output; a cold mapper normally
    # writes numbered submodels. Both are official layouts, neither is failure.
    return [p for p in [root,*sorted(p for p in root.iterdir() if p.is_dir())]
            if all((p/name).is_file() for name in ('cameras.bin','images.bin','points3D.bin'))]


def completed_mapper(root,unit,invocation,hashes,source):
    """Recover only the completed native stage, without replaying failed control."""
    if root.parent!=EXPERIMENTS or not unit or not invocation:
        raise ValueError('Completed mapper requires its exact private attempt and terminal unit')
    fields=dict(line.split('=',1) for line in subprocess.check_output(['systemctl','--user','show',unit,
        '-p','MainPID','-p','ActiveState','-p','InvocationID'],text=True).splitlines() if '=' in line)
    if fields.get('MainPID')!='0' or fields.get('ActiveState') not in {'failed','inactive'} or fields.get('InvocationID')!=invocation:
        raise ValueError('Do not read or replay an active mapper attempt')
    failure=json.loads((root/'failure.json').read_text())
    identity=json.loads((root/'input-identity.json').read_text())
    intent=json.loads((root/'intent.json').read_text())
    audits=json.loads((root/'splatcapture-ba-060.json').read_text())
    if failure.get('type')!='RuntimeError' or failure.get('message')!='Continuation returned no usable finite model':
        raise ValueError('Only the known output-layout adapter failure is recoverable here')
    if identity['source_hashes']!=hashes or Path(intent['source'])!=source or len(audits)!=1:
        raise ValueError('Completed mapper belongs to different immutable input data')
    if audits[0]['command']!='mapper' or audits[0]['exit_code']!=0:
        raise ValueError('Native mapper did not complete successfully')
    return {'root':str(root),'unit':unit,'invocation':invocation,'native_mapper_exit_code':0,
        'native_mapping_replayed':False,'controller_failure_preserved':True,
        'receipt_hashes':{str(p):digest(p) for p in (root/'failure.json',root/'input-identity.json',
            root/'intent.json',root/'splatcapture-ba-060.json',root/'mapper.log')},
        'model_hashes':{str(p):digest(p) for directory in model_directories(root/'models') for p in directory.glob('*.bin')}}


def ba_environment(root,runtime,gpu,ba_config=None):
    env={k:v for k,v in os.environ.items() if k in {'PATH','USER','LOGNAME','LANG','LC_ALL','TZ'}}
    env.update(GPU=str(gpu),CUDA_VISIBLE_DEVICES=str(gpu),CUDA_DEVICE_ORDER='PCI_BUS_ID',
        OOOSPLAT_COLMAP_BACKEND='ooosplat-060',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1',
        OMP_NUM_THREADS='8',OMP_THREAD_LIMIT='32',PYTHONPATH=str(runtime/'scripts'),TMPDIR=str(root/'tmp'))
    for variable,name in [('XDG_CACHE_HOME','cache'),('XDG_CONFIG_HOME','config'),('XDG_DATA_HOME','data')]:
        env[variable]=str(root/'xdg'/name)
    if ba_config is not None:
        env['OOOSPLAT_PIPELINE_CONFIG']=str(ba_config)
    return env


def worker_ba(root,command,database,runtime,gpu,phase=None,ba_config=None):
    """Run existing official selector/probe/safe-Ceres-retry in a child process."""
    from plain_performance import bound_mapper_threads
    command=bound_mapper_threads(command)
    env=ba_environment(root,runtime,gpu,ba_config)
    label=phase or command[1]
    path=root/f'{label}-request.json'
    save(path,{'command':command,'database':str(database),'runtime_repo':str(runtime),
        'experimental_ba_config':str(ba_config) if ba_config else None})
    log=root/f'{label}.log'
    tick=time.monotonic()
    with log.open('x') as stream:
        subprocess.run([sys.executable,str(Path(__file__)),'run-ba',str(path)],env=env,
            stdout=stream,stderr=subprocess.STDOUT,check=True,timeout=3600)
    return time.monotonic()-tick


def run_ba_cli():
    request=json.loads(Path(sys.argv[2]).read_text())
    sys.path.insert(0,str(Path(request['runtime_repo'])/'scripts'))
    import ooosplat_060_ba as backend
    database=Path(request['database'])
    audit=database.parent/'splatcapture-ba-060.json'
    previous=json.loads(audit.read_text()) if audit.exists() else []
    # Phases have separate Python children. Preserve upstream's session-wide
    # disable rule instead of re-enabling a failed backend in the next child.
    if any(row.get('retried_ceres') and str(row.get('physical_gpu'))==os.environ.get('GPU') for row in previous):
        runtime=backend.configuration(os.environ)
        backend.DISABLED[runtime['binary']+':'+os.environ['GPU']]='retained Ceres after an earlier phase Caspar failure'
    backend.run(request['command'],database)


def main():
    import pycolmap
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('source-completion','seed-model','frame-reference','feature-source','runtime-repo','output'):
        parser.add_argument('--'+name,type=Path,required=name!='feature-source')
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    parser.add_argument('--completed-mapper-attempt',type=Path)
    parser.add_argument('--completed-mapper-unit')
    parser.add_argument('--completed-mapper-invocation')
    args=parser.parse_args()
    if os.environ.get('CUDA_VISIBLE_DEVICES')!=str(args.gpu) or os.environ.get('CUDA_DEVICE_ORDER')!='PCI_BUS_ID':
        raise ValueError('Expose exactly the explicitly leased physical GPU')
    root=args.output.resolve()
    if root.exists() or root.parent!=EXPERIMENTS:
        raise ValueError('Use a NEW private data1 attempt')
    completion_path=args.source_completion.resolve(strict=True)
    completed=json.loads(completion_path.read_text())
    source_job=Path(completed['job']).resolve(strict=True)
    receipt=completed['summary']['main_first_receipts'][0]
    image_path=Path(receipt['image_path']).resolve(strict=True)
    project=image_path.parent.parent
    source_db=Path(receipt['database_path']).resolve(strict=True)
    seed_path=args.seed_model.resolve(strict=True)
    baseline=project/'work/colmap/sparse/0'
    if not source_job.is_relative_to(EXPERIMENTS) or not project.is_relative_to(source_job) or not source_db.is_relative_to(project/'work/colmap') or not seed_path.is_relative_to(Path(receipt['main_models_path']).resolve(strict=True)):
        raise ValueError('Explicit main-map/source identities escape the completed control')
    if completed['production_modified'] or completed['platform_mutated']:
        raise ValueError('Expected the completed isolated online-algorithm control')
    source_parent=completion_path.parent
    if not json.loads((source_parent/'complete.json').read_text())['completed']:
        raise ValueError('Source control workflow has not completed')
    reference=args.frame_reference.resolve(strict=True)
    feature_source=args.feature_source.resolve(strict=True) if args.feature_source else None
    inventory,timestamps,video_sha,duration,reference_files,feature_fields=frame_reference(reference,feature_source)
    plan_path=source_job/'dynamic-frame-plan.json'
    plan=json.loads(plan_path.read_text())
    video=Path(plan['source_path']).resolve(strict=True)
    if plan['source_sha256']!=video_sha or digest(video)!=video_sha:
        raise ValueError('Control and reference are not the same complete original video')
    protected=[completion_path,source_parent/'complete.json',plan_path,source_job/'camera-views.json',video,
        source_db,*seed_path.glob('*.bin'),*baseline.glob('*.bin'),*reference_files]
    for artifact in completed['artifacts'].values():
        path=Path(artifact['path']).resolve(strict=True)
        if path.stat().st_size!=artifact['bytes'] or digest(path)!=artifact['sha256']:
            raise ValueError('Original control result changed')
        protected.append(path)
    with sqlite3.connect(source_db.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        names=[name for name, in db.execute('SELECT name FROM images ORDER BY name')]
        if names!=sorted(inventory) or len(names)!=receipt['prepared_images']:
            raise ValueError('Full original frame inventory changed')
        seed=pycolmap.Reconstruction(seed_path)
        seed_audit=seed_feature_identity(seed,db)
    for name in names:
        match=re.fullmatch(r'frame_(\d+)\.jpg',name)
        path=image_path/name
        if match is None or int(match[1])!=inventory[name]['source_frame_index'] or digest(path)!=inventory[name]['sha256']:
            raise ValueError('Original RGB/source-frame identity changed')
        protected.append(path)
    hashes={str(path):digest(path) for path in protected}
    if any([args.completed_mapper_attempt,args.completed_mapper_unit,args.completed_mapper_invocation]) and not all(
            [args.completed_mapper_attempt,args.completed_mapper_unit,args.completed_mapper_invocation]):
        raise ValueError('Recovery requires completed private attempt, exact unit and invocation')
    recovered=completed_mapper(args.completed_mapper_attempt.resolve(strict=True),args.completed_mapper_unit,args.completed_mapper_invocation,
        hashes,source_job) if args.completed_mapper_attempt else None
    runtime=args.runtime_repo.resolve(strict=True)
    sys.path.insert(0,str(runtime/'scripts'))
    from ooosplat_060_runtime import configuration
    from ooosplat_engine import verify_colmap
    engines=verify_colmap(configuration({}))
    identity=production_identity()
    root.mkdir()
    for directory in ('tmp','models','seed','triangulated','final-ba','sfm','xdg/cache','xdg/config','xdg/data'):
        (root/directory).mkdir(parents=True)
    snapshot=snapshot_database(source_db,root/'database.db')
    for path in seed_path.glob('*.bin'):
        shutil.copy2(path,root/'seed'/path.name)
        if digest(root/'seed'/path.name)!=hashes[str(path)]:
            raise ValueError('Copied seed differs from the original main map')
    save(root/'seed-identity.json',{**seed_audit,'source_seed':str(seed_path),'points3D':len(seed.points3D),
        'registered_images_in_completed_control':completed['summary']['registered_images']})
    save(root/'input-identity.json',{'source_hashes':hashes,'source_completion':str(completion_path),
        'source_observation_database':str(source_db),'observation_project_path':str(project),
        'original_rgb_sha256':{name:inventory[name]['sha256'] for name in names},'ordered_images':names,
        'frame_timestamps':timestamps,'duration':duration,'source_video':str(video),'source_video_sha256':video_sha,
        'source_frames_removed':False,'full_frame_count':len(names),'source_2d_matching_reused':True,
        'candidate_mapping_feature_family':'native_sift',
        **feature_fields})
    save(root/'database-snapshot.json',{'source':str(source_db),'all_table_identities_equal':True,'tables':snapshot})
    save(root/'intent.json',{'time':time.time(),'source':str(source_job),'seed_model':str(seed_path),'gpu':args.gpu,
        'source_geometry_imported':True,'seed_initialization_explicit':True,'source_2d_matching_reused':True,
        'remaining_registration_method':'official mapper --input_path','main_frames_permanently_fixed':False,
        'ba_convergence_tolerance':0.0,'mapper_random_seed':42,'official_060_ba_selector_used':True,
        'reused_completed_mapper':recovered,
        'full_training':False,'source_code_sha256':{p.name:digest(p) for p in CODE.glob('*.py')}})
    timings={}
    started=time.monotonic()
    try:
        with lease(args.gpu) as waited:
            status(root,'incremental-continuation')
            if recovered:
                origin=Path(recovered['root'])/'models'
                shutil.copytree(origin,root/'models',dirs_exist_ok=True)
                if recovered['model_hashes']!={p:digest(Path(p)) for p in recovered['model_hashes']}:
                    raise ValueError('Completed mapper output changed during read-only recovery')
                if any(digest(root/'models'/Path(p).relative_to(origin))!=sha for p,sha in recovered['model_hashes'].items()):
                    raise ValueError('Copied completed map differs from native output')
            else:
                timings['mapper_continuation']=worker_ba(root,command_options(engines['binary'],root/'database.db',image_path,root/'seed',root/'models'),root/'database.db',runtime,args.gpu)
            candidates=[]
            for path in model_directories(root/'models'):
                candidates.append({'path':str(path),**model_stats(pycolmap.Reconstruction(path))})
            valid=[row for row in candidates if row['finite_usable']]
            if not valid:
                raise RuntimeError('Continuation returned no usable finite model')
            selected=max(valid,key=lambda row:row['registered_images'])
            save(root/'mapper-result.json',{'candidates':candidates,'selected':selected})
            commands=final_commands(engines['binary'],root/'database.db',image_path,Path(selected['path']),root/'triangulated',root/'final-ba')
            for phase,command in zip(('triangulation','global-ba'),commands):
                status(root,phase)
                timings[phase]=worker_ba(root,command,root/'database.db',runtime,args.gpu)
        for path in (root/'final-ba').glob('*.bin'):
            shutil.copy2(path,root/'sfm'/path.name)
        model=pycolmap.Reconstruction(root/'sfm')
        if not model_stats(model)['finite_usable']:
            raise ValueError('Final refined map is invalid')
        with sqlite3.connect((root/'database.db').as_uri()+'?mode=ro',uri=True) as db:
            if table_fingerprints(db)!=snapshot:
                raise ValueError('Continuation changed cached image/features/matches identities')
        assert hashes=={path:digest(Path(path)) for path in hashes}
        after=production_identity()
        save(root/'report.json',{'input_images':len(names),**model_stats(model),'candidates':candidates,
            'seed_registered_images':seed.num_reg_images(),'phase_seconds':timings,'source_geometry_imported':True,
            'main_seed_reused':True,'original_rgb_and_full_2d_database_unchanged':True,
            'source_frames_removed':False,'registered_names':sorted(im.name for im in model.images.values() if im.has_pose),
            'cameras':{str(i):{'model':str(c.model),'width':c.width,'height':c.height,'params':c.params.tolist()} for i,c in model.cameras.items()},
            'full_training':False,'visual_quality_accepted':None,'summary':model.summary()})
        save(root/'complete.json',{'time':time.time(),'source':str(source_job),'queue_seconds':waited,
            'elapsed_active_seconds':time.monotonic()-started-waited,'source_matching_and_seed_mapping_reused':True,
            'completed_continuation_reused':bool(recovered),'continuation_time_included':not bool(recovered),
            'production_before':identity,'production_after':after,'production_identity_unchanged':identity==after})
        status(root,'completed')
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='run-ba':
        run_ba_cli()
    else:
        main()
