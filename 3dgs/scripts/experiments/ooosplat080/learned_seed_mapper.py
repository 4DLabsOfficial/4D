"""Private strong-pose seed + re-triangulated tracks + official mapper.

Keep the completed original main-map camera initialization, but never its SIFT
feature rows/points. Reuse completed SP+LG 2D observations of identical RGB,
triangulate a NEW known-pose seed, then grow all views with native COLMAP.
An explicit native-SIFT control reuses original SIFT rows/raw matches instead,
with native verifier defaults and no learned inference or old 3D landmarks.
Research weights only. No production, App, source-map or platform mutations.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import numpy as np

from artifact_io import digest,save
from auxiliary_feature_map import fixed_model_audit
from compare_hloc_geometry import observation_context,observation_database
from global_viewgraph_benchmark import snapshot_database,table_fingerprints
from refinement_benchmark import EXPERIMENTS,lease,production_identity,status
from seeded_mapper_benchmark import ba_environment,command_options,final_commands,model_directories,model_stats,seed_feature_identity,worker_ba
from calibrated_verification import reverify_calibrated_matches
from plain_performance import enabled as speed_enabled, reuse_verified


def experimental_ba_configuration(config,keypoints):
    """Change only the upstream performance heuristic, not geometry thresholds."""
    if keypoints!=1000000 or config['caspar']['minimumKeypoints']!=2000000 or config['caspar']['minimumVerifiedMatches']!=2000000:
        raise ValueError('Expected explicit controlled 2M -> 1M keypoint heuristic experiment')
    selected=copy.deepcopy(config)
    selected['caspar']['minimumKeypoints']=keypoints
    return selected


def rename_images(db,aliases):
    """Rename aliases, NEVER reorder image IDs or detector/track feature rows."""
    original={n:i for i,n in db.execute('SELECT image_id,name FROM images')}
    if len(set(aliases.values()))!=len(aliases) or set(original)!=set(aliases.values()):
        raise ValueError('Learned DB aliases are not the exact full RGB bijection')
    if set(original)&set(aliases):
        raise ValueError('In-place aliases would collide with original-frame names')
    for name,alias in aliases.items():
        db.execute('UPDATE images SET name=? WHERE image_id=?',(name,original[alias]))
    return {name:original[alias] for name,alias in aliases.items()}


def mapping_observations(inputs,native_sift=False):
    """An explicit detector choice, never mix learned/SIFT feature row indices."""
    path=observation_database(inputs) if native_sift else Path(inputs['learned_observation_database'])
    if str(path) not in inputs['source_hashes']:
        raise ValueError('Mapping database is not part of the immutable source identity')
    return path.resolve(strict=True),'native_sift' if native_sift else 'superpoint'


def native_image_ids(db,order):
    ids={name:i for i,name in db.execute('SELECT image_id,name FROM images')}
    if len(order)!=len(set(order)) or set(ids)!=set(order):
        raise ValueError('Native SIFT database does not cover the same canonical RGB inventory')
    return ids


def known_pose_arguments(binary,database,images,seed,output):
    return [str(binary),'point_triangulator','--database_path',str(database),'--image_path',str(images),
        '--input_path',str(seed),'--output_path',str(output),'--clear_points','1','--refine_intrinsics','0',
        '--Mapper.fix_existing_frames','1','--Mapper.num_threads','8',
        '--Mapper.ba_refine_focal_length','0','--Mapper.ba_refine_principal_point','0',
        '--Mapper.ba_refine_extra_params','0','--Mapper.ba_refine_sensor_from_rig','0']


def frozen_reference_commands(mapper,finals):
    """Official known-map localization: preserve old poses and shared K.

    The incremental mapper optimizes the NEW cameras against the fixed seed.
    Afterwards only points are refined; a free final BA must not undo anchors.
    """
    mapper=mapper.copy()
    mapper[mapper.index('--Mapper.fix_existing_frames')+1]='1'
    lock_intrinsics=['--Mapper.ba_refine_focal_length','0',
        '--Mapper.ba_refine_principal_point','0','--Mapper.ba_refine_extra_params','0',
        '--Mapper.ba_refine_sensor_from_rig','0']
    # IncrementalPipelineOptions.get_mapper() propagates ba_refine_* to
    # abs_pose_refine_*. These nested PnP fields are NOT separate CLI options.
    mapper+=lock_intrinsics
    tri,ba=[argv.copy() for argv in finals]
    tri+=lock_intrinsics+['--Mapper.fix_existing_frames','1']
    ba+=['--BundleAdjustment.refine_focal_length','0',
         '--BundleAdjustment.refine_principal_point','0','--BundleAdjustment.refine_extra_params','0',
         '--BundleAdjustment.refine_rig_from_world','0','--BundleAdjustment.refine_sensor_from_rig','0']
    return mapper,[tri,ba]


def unsupported_options(argv,help_text):
    supported=set(re.findall(r'^\s+(--[A-Za-z0-9_.-]+)(?:\s|$)',help_text,re.MULTILINE))
    if not supported:
        raise ValueError('Native help contains no option schema')
    return sorted({value.split('=',1)[0] for value in argv[2:] if value.startswith('--')}-supported)


def native_option_preflight(binary,commands,environment,destination):
    rows=[]
    for argv in commands:
        result=subprocess.run([str(binary),argv[1],'--help'],env=environment,
            text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,check=True,timeout=30)
        unsupported=unsupported_options(argv,result.stdout)
        if unsupported:
            raise ValueError(f'Unsupported native {argv[1]} options: {unsupported}')
        rows.append({'command':argv[1],'all_declared_options_supported':True,
                     'declared_options':sorted(value for value in argv[2:] if value.startswith('--'))})
    save(destination,{'native_binary':str(binary),'commands':rows,'database_not_opened_by_help':True})


def seed_location_allowed(path,project,scope):
    if scope=='main':
        return path.is_relative_to(project/'work/colmap/splatcapture-main-first/main_sparse')
    return scope=='full' and path==project/'work/colmap/sparse/0'


def verified_seed_checkpoint(root,unit,invocation,hashes):
    """Reuse an immutable completed stage, not a live mapper's partial output."""
    if root.parent!=EXPERIMENTS:
        raise ValueError('Checkpoint must be an explicit private stage')
    raw=subprocess.check_output(['systemctl','--user','show',unit,'-p','InvocationID'],text=True)
    if raw.strip()!=f'InvocationID={invocation}':
        raise ValueError('Checkpoint producer is not the original exact invocation')
    recorded=json.loads((root/'input-identity.json').read_text())
    audits=json.loads((root/'splatcapture-ba-060.json').read_text())
    first=audits[0] if audits else {}
    if recorded['source_hashes']!=hashes or first.get('command')!='point_triangulator' or first.get('exit_code')!=0:
        raise ValueError('Known-pose seed lacks a completed native stage on identical inputs')
    flags=first.get('retry_arguments',first['effective_arguments'])
    if flags[flags.index('--output_path')+1]!=str(root/'learned-seed'):
        raise ValueError('Native receipt does not bind the explicit known-pose seed')
    identity=json.loads((root/'learned-seed-identity.json').read_text())
    if not identity['all_seed_image_ids_names_cameras_and_feature_rows_verified']:
        raise ValueError('Known-pose detector axis was not validated')
    paths=[*sorted((root/'learned-seed').glob('*.bin')),root/'learned-seed-identity.json',root/'input-identity.json']
    if not {'images.bin','cameras.bin','points3D.bin'}<={p.name for p in paths}:
        raise ValueError('Checkpoint model is incomplete')
    return {'source':str(root),'unit':unit,'invocation':invocation,'native_stage_receipt':first,
        'source_hashes':{str(p):digest(p) for p in paths},'active_later_mapping_output_not_used':True}


def main():
    import pycolmap
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('source','seed-model','runtime-repo','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    parser.add_argument('--mapper-function-tolerance',type=float,choices=[0.,1e-6],default=0.)
    parser.add_argument('--seed-checkpoint',type=Path)
    parser.add_argument('--seed-checkpoint-unit')
    parser.add_argument('--seed-checkpoint-invocation')
    parser.add_argument('--experimental-caspar-min-keypoints',type=int,choices=[1000000])
    parser.add_argument('--reverify-calibration',action='store_true')
    parser.add_argument('--post-ba-cleanup',action='store_true')
    parser.add_argument('--seed-scope',choices=['main','full'],default='main')
    parser.add_argument('--fixed-reference-map',action='store_true')
    parser.add_argument('--degensac',action='store_true')
    parser.add_argument('--verification-seed',type=int)
    parser.add_argument('--native-sift',action='store_true',help='Opt-in original full SIFT rows and raw matches; native verifier defaults; never imports old landmarks')
    parser.add_argument('--allow-official-cpu-ba',action='store_true',help='Fresh generalization: retain the official selector CPU fallback when its GPU thresholds are not met')
    args=parser.parse_args()
    root=args.output.resolve()
    if root.exists() or root.parent!=EXPERIMENTS or os.environ.get('CUDA_VISIBLE_DEVICES')!=str(args.gpu):
        raise ValueError('Use a new private attempt and its explicitly leased GPU')
    if (args.degensac or args.verification_seed is not None) and not args.reverify_calibration:
        raise ValueError('DEGENSAC/verification seed requires actual calibrated match re-verification')
    if args.native_sift and (not args.reverify_calibration or args.seed_checkpoint):
        raise ValueError('Native observations require fresh calibrated verification and new known-pose tracks')
    source=args.source.resolve(strict=True)
    if not source.is_relative_to(EXPERIMENTS):
        raise ValueError('Source must be a completed private experiment')
    done=json.loads((source/'complete.json').read_text())
    if not done['production_identity_unchanged'] or (source/'failure.json').exists():
        raise ValueError('Source geometry workflow did not complete')
    inputs=json.loads((source/'input-identity.json').read_text())
    source_job=Path(json.loads((source/'intent.json').read_text())['source'])
    project,_=observation_context(inputs,source_job)
    images=project/'work/colmap_frames'
    seed_path=args.seed_model.resolve(strict=True)
    if not seed_location_allowed(seed_path,project,args.seed_scope):
        raise ValueError('Use an explicitly identified original main or full reference map')
    if args.fixed_reference_map and args.seed_scope!='full':
        raise ValueError('Fixed full-map localization requires the actual completed full reference')
    hashes=inputs['source_hashes'].copy()
    paths=[source/'complete.json',source/'input-identity.json',source/'intent.json',*seed_path.glob('*.bin')]
    hashes.update({str(p):digest(p) for p in paths})
    if hashes!={p:digest(Path(p)) for p in hashes}:
        raise ValueError('Source RGB/maps/learned observations changed')
    options=[args.seed_checkpoint,args.seed_checkpoint_unit,args.seed_checkpoint_invocation]
    if any(options) and not all(options):
        raise ValueError('Seed checkpoint needs path, exact producer unit and invocation')
    if (args.reverify_calibration or args.seed_scope=='full') and any(options):
        raise ValueError('A changed verification/reference scope requires NEW known-pose tracks')
    checkpoint=verified_seed_checkpoint(args.seed_checkpoint.resolve(strict=True),args.seed_checkpoint_unit,
        args.seed_checkpoint_invocation,hashes) if args.seed_checkpoint else None
    if checkpoint:
        hashes.update(checkpoint['source_hashes'])
    configuration_path=source_job/'ooosplat-training-config.json'
    modified_ba=None
    if args.experimental_caspar_min_keypoints is not None:
        modified_ba=experimental_ba_configuration(json.loads(configuration_path.read_text()),args.experimental_caspar_min_keypoints)
        hashes[str(configuration_path)]=digest(configuration_path)
    seed=pycolmap.Reconstruction(seed_path)
    if len(seed.cameras)!=1:
        raise ValueError('Expected original shared calibration')
    original_camera=next(iter(seed.cameras.values()))
    learned_db,feature_family=mapping_observations(inputs,args.native_sift)
    aliases=inputs['learned_image_name_by_model_image']
    before=production_identity()
    runtime=args.runtime_repo.resolve(strict=True)
    sys.path.insert(0,str(runtime/'scripts'))
    from ooosplat_060_runtime import configuration
    from ooosplat_engine import verify_colmap
    engines=verify_colmap(configuration({}))
    root.mkdir()
    for name in ('tmp','pose-only-reference','learned-seed','models','triangulated','final-ba','sfm','xdg/cache','xdg/config','xdg/data'):
        (root/name).mkdir(parents=True)
    planned=command_options(engines['binary'],root/'database.db',images,root/'learned-seed',root/'models')
    planned_finals=final_commands(engines['binary'],root/'database.db',images,root/'models',root/'triangulated',root/'final-ba')
    if args.fixed_reference_map:
        planned,planned_finals=frozen_reference_commands(planned,planned_finals)
    planned_seed=known_pose_arguments(engines['binary'],root/'database.db',images,root/'pose-only-reference',root/'learned-seed')
    if speed_enabled():
        for command in [planned,planned_seed,*planned_finals]:
            if '--Mapper.num_threads' in command:
                command[command.index('--Mapper.num_threads')+1]='16'
    if args.verification_seed is not None:
        seed_option=['--Mapper.random_seed',str(args.verification_seed)]
        planned_seed+=seed_option
        planned_finals[0]+=seed_option
    help_env=os.environ.copy()
    help_env['LD_LIBRARY_PATH']=engines['library_path']
    native_option_preflight(engines['binary'],[planned,*planned_finals,planned_seed],
        help_env,root/'native-option-preflight.json')
    ba_config=root/'experimental-ba-config.json' if modified_ba is not None else None
    if ba_config:
        save(ba_config,modified_ba)
    snapshot=snapshot_database(learned_db,root/'database.db')
    with sqlite3.connect(root/'database.db') as db:
        ids=native_image_ids(db,inputs['ordered_images']) if args.native_sift else rename_images(db,aliases)
        cameras=list(db.execute('SELECT camera_id,model,width,height FROM cameras'))
        expected=(original_camera.camera_id,int(original_camera.model),original_camera.width,original_camera.height)
        if cameras!=[expected]:
            raise ValueError('Learned feature pixels/calibration groups differ from original seed')
        db.execute('UPDATE cameras SET params=?,prior_focal_length=1 WHERE camera_id=?',
            (np.asarray(original_camera.params,dtype='<f8').tobytes(),original_camera.camera_id))
        db.commit()
    if speed_enabled():
        if not args.reverify_calibration or args.native_sift:
            raise ValueError('Optimized plain method requires same-run calibrated SP verification')
        verification=json.loads((source/'single-calibrated-verification.json').read_text())
        reverified=reuse_verified(root/'database.db',verification,args.verification_seed,args.degensac)
        save(root/'calibrated-verification.json',reverified)
    else:
        reverified=reverify_calibrated_matches(root/'database.db',root,pycolmap,args.degensac,args.verification_seed,
            profile='native' if args.native_sift else 'hloc') if args.reverify_calibration else None
    with sqlite3.connect((root/'database.db').as_uri()+'?mode=ro',uri=True) as db:
        expected_tables=table_fingerprints(db)
    reference=pycolmap.Reconstruction()
    for camera in seed.cameras.values():
        reference.add_camera(copy.deepcopy(camera))
    for rig in seed.rigs.values():
        reference.add_rig(copy.deepcopy(rig))
    for image in seed.images.values():
        if image.has_pose:
            clean=pycolmap.Image(name=image.name,camera_id=image.camera_id,image_id=ids[image.name])
            reference.add_image_with_trivial_frame(clean,image.cam_from_world())
    reference.write(root/'pose-only-reference')
    save(root/'database-snapshot.json',{'source':str(learned_db),'source_tables':snapshot,
        'prepared_tables':expected_tables,'image_names_renamed_only':not args.native_sift,
        'source_image_ids_feature_rows_and_match_indices_preserved':True,
        'initial_calibration_imported_explicitly_from_original_seed':True})
    save(root/'input-identity.json',{**inputs,'source_hashes':hashes,
        'candidate_mapping_feature_family':feature_family,'learned_features_used_for_candidate_mapping':not args.native_sift,
        'old_sift_detector_rows_or_landmarks_imported':args.native_sift,
        'old_sift_detector_rows_imported':args.native_sift,'old_sift_landmarks_imported':False})
    save(root/'intent.json',{'time':time.time(),'source':str(source_job),'source_attempt':str(source),
        'original_seed':str(seed_path),'gpu':args.gpu,'research_only_weights':True,
        'seed_scope':args.seed_scope,'fixed_reference_map':args.fixed_reference_map,
        'source_poses_and_calibration_imported':True,'source_3d_landmarks_imported':False,
        'old_sift_features_imported':args.native_sift,'mapping_feature_family':feature_family,'full_training':False,
        'known_pose_seed_checkpoint':checkpoint,'mapper_function_tolerance':args.mapper_function_tolerance,
        'experimental_caspar_config':str(ba_config) if ba_config else None,
        'calibrated_match_reverification':reverified,'official_post_ba_cleanup':args.post_ba_cleanup,
        'source_code_sha256':{p.name:digest(p) for p in Path(__file__).parent.glob('*.py')}})
    timings={}
    tick=time.monotonic()
    try:
        with lease(args.gpu) as waited:
            status(root,'known-pose-learned-seed')
            if checkpoint:
                origin=Path(checkpoint['source'])/'learned-seed'
                shutil.copytree(origin,root/'learned-seed',dirs_exist_ok=True)
                if any(digest(root/'learned-seed'/Path(p).name)!=sha for p,sha in checkpoint['source_hashes'].items()
                       if Path(p).parent==origin):
                    raise ValueError('Copied checkpoint does not match completed native output')
            else:
                seed_args=known_pose_arguments(engines['binary'],root/'database.db',
                    images,root/'pose-only-reference',root/'learned-seed')
                if args.verification_seed is not None:seed_args+=['--Mapper.random_seed',str(args.verification_seed)]
                timings['known_pose_seed']=worker_ba(root,seed_args,root/'database.db',runtime,args.gpu,phase='known-pose-seed',ba_config=ba_config)
            built=pycolmap.Reconstruction(root/'learned-seed')
            registered={i:im for i,im in built.images.items() if im.has_pose}
            audit=fixed_model_audit(reference,SimpleNamespace(images=registered,cameras=built.cameras))
            with sqlite3.connect((root/'database.db').as_uri()+'?mode=ro',uri=True) as db:
                audit.update(seed_feature_identity(SimpleNamespace(images=registered,num_reg_images=lambda:len(registered)),db))
            if not built.points3D:
                raise ValueError('Known poses have no usable new detector tracks')
            save(root/'learned-seed-identity.json',{**audit,'points3D':len(built.points3D),
                'no_original_sift_rows_or_points':not args.native_sift,'old_sift_landmarks_imported':False})
            if ba_config:
                status(root,'official-caspar-execution-probe')
                from ooosplat_060_runtime import ROOT
                env=ba_environment(root,runtime,args.gpu,ba_config)
                env['LD_LIBRARY_PATH']=engines['library_path']
                selection=json.loads(subprocess.check_output([str(ROOT/'ooosplat-ba-select'),'--colmap',
                    engines['binary'],'--database',str(root/'database.db')],env=env,text=True,timeout=180))
                save(root/'official-caspar-probe.json',selection)
                if selection['gpu_index']!=0 and not args.allow_official_cpu_ba:
                    raise RuntimeError('Experimental performance configuration did not pass official GPU execution probe')
            status(root,'learned-seed-continuation')
            argv=command_options(engines['binary'],root/'database.db',images,root/'learned-seed',root/'models')
            argv[argv.index('--Mapper.ba_global_function_tolerance')+1]=str(args.mapper_function_tolerance)
            if args.fixed_reference_map:
                argv,_=frozen_reference_commands(argv,[[],[]])
            timings['mapper_continuation']=worker_ba(root,argv,root/'database.db',runtime,args.gpu,ba_config=ba_config)
            candidates=[{'path':str(p),**model_stats(pycolmap.Reconstruction(p))} for p in model_directories(root/'models')]
            valid=[r for r in candidates if r['finite_usable']]
            if not valid:
                raise ValueError('No finite learned continuation')
            selected=max(valid,key=lambda r:r['registered_images'])
            save(root/'mapper-result.json',{'candidates':candidates,'selected':selected})
            finals=final_commands(engines['binary'],root/'database.db',images,
                    Path(selected['path']),root/'triangulated',root/'final-ba')
            if args.fixed_reference_map:
                _,finals=frozen_reference_commands(argv,finals)
            for phase,command in zip(('triangulation','global-ba'),finals):
                if phase=='triangulation' and args.verification_seed is not None:
                    command+=['--Mapper.random_seed',str(args.verification_seed)]
                status(root,phase)
                timings[phase]=worker_ba(root,command,root/'database.db',runtime,args.gpu,phase=phase,ba_config=ba_config)
        for p in (root/'final-ba').glob('*.bin'):
            shutil.copy2(p,root/'sfm'/p.name)
        model=pycolmap.Reconstruction(root/'sfm')
        if args.post_ba_cleanup:
            from post_ba_cleanup import official_filter,camera_state,assert_camera_state
            cameras_before=camera_state(model)
            filtered=official_filter(model,pycolmap)
            assert_camera_state(cameras_before,camera_state(model))
            model.write(root/'sfm')
            save(root/'post-ba-cleanup.json',filtered)
        if not model_stats(model)['finite_usable']:
            raise ValueError('Final learned model is invalid')
        if args.fixed_reference_map:
            if not set(reference.images)<=set(model.images):
                raise ValueError('A fixed original camera disappeared')
            final_reference=SimpleNamespace(images={i:model.images[i] for i in reference.images},cameras=model.cameras)
            save(root/'final-fixed-reference-audit.json',fixed_model_audit(reference,final_reference))
        with sqlite3.connect((root/'database.db').as_uri()+'?mode=ro',uri=True) as db:
            if table_fingerprints(db)!=expected_tables:
                raise ValueError('Mapping modified prepared input identities')
        assert hashes=={p:digest(Path(p)) for p in hashes}
        after=production_identity()
        save(root/'report.json',{'input_images':len(inputs['ordered_images']),**model_stats(model),
            'phase_seconds':timings,'source_geometry_imported':True,'main_seed_reused':args.seed_scope=='main',
            'source_full_reference_reused':args.seed_scope=='full','reference_poses_fixed':args.fixed_reference_map,
            'source_poses_imported':True,'source_landmarks_imported':False,'source_frames_removed':False,
            'new_learned_tracks_triangulated':not args.native_sift,'new_native_sift_tracks_triangulated':args.native_sift,
            'mapping_feature_family':feature_family,'registered_names':sorted(im.name for im in model.images.values() if im.has_pose),
            'cameras':{str(i):{'params':c.params.tolist(),'width':c.width,'height':c.height,'model':str(c.model)} for i,c in model.cameras.items()},
            'full_training':False,'visual_quality_accepted':None,'summary':model.summary()})
        save(root/'complete.json',{'time':time.time(),'queue_seconds':waited,
            'elapsed_active_seconds':time.monotonic()-tick-waited+(reverified['seconds'] if reverified else 0.),
            'calibrated_verification_seconds_included':reverified['seconds'] if reverified else 0.,
            'existing_learned_feature_matching_reused':not args.native_sift,'existing_native_sift_matching_reused':args.native_sift,
            'completed_known_pose_seed_reused':bool(checkpoint),'known_pose_seed_time_included':not bool(checkpoint),
            'production_before':before,'production_after':after,'production_identity_unchanged':before==after})
        status(root,'completed')
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    main()
