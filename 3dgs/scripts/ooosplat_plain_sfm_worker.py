"""Production adapter for the tested main-map + SP/LightGlue ordinary route.

The enclosing native job owns the GPU lease/cgroup. Never reacquire a lease,
import an old job, reduce input coverage or change the Brush training recipe.
"""
from __future__ import annotations

from contextlib import closing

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

SCRIPTS=Path(__file__).resolve().parent
sys.path.insert(0,str(SCRIPTS/'experiments/ooosplat080'))
from artifact_io import digest,save
from auxiliary_feature_map import candidate_pairs,fixed_model_audit
from learned_observation_audit import configure_offline_hloc
from learned_seed_mapper import known_pose_arguments,rename_images
from plain_performance import PROFILE as SPEED_PROFILE,verify_once
from post_ba_cleanup import official_filter,camera_state,assert_camera_state
from seeded_mapper_benchmark import command_options,final_commands,model_directories,model_stats,seed_feature_identity
from ooosplat_plain_sfm import DIRECTORY,PHASE_MARKER,record,verify_runtime
from ooosplat_cpu_budget import native_command
from ooosplat_photo_calibration import apply_calibration, new_learned_database


def registered(model):
    images={i:im for i,im in model.images.items() if im.has_pose}
    return SimpleNamespace(images=images,cameras=model.cameras,num_reg_images=lambda:len(images))


def posed_cameras(model):
    ids = {image.camera_id for image in model.images.values() if image.has_pose}
    return [model.cameras[camera_id] for camera_id in sorted(ids)]


def audit_seed(reference, model, *, multi):
    if not multi:
        return fixed_model_audit(reference, registered(model))
    # A partial main map may keep extra unposed cameras in one reconstruction
    # but not the other. Audit every actual posed camera and all feature rows.
    def posed(model):
        view = registered(model)
        view.cameras = {camera.camera_id: camera for camera in posed_cameras(model)}
        return view
    return fixed_model_audit(posed(reference), posed(model))


def ba_configurations(original):
    learned=copy.deepcopy(original)
    learned['caspar']['minimumKeypoints']=1000000
    learned['caspar']['minimumVerifiedMatches']=2000000
    # The tested 500-view main-map override is in ooosplat_060_ba. A tiny
    # one-level video is NOT that experiment; retain upstream backend gates.
    return learned,copy.deepcopy(original)


def pose_reference(model,ids,pycolmap):
    reference=pycolmap.Reconstruction()
    for camera in model.cameras.values():reference.add_camera(copy.deepcopy(camera))
    for rig in model.rigs.values():reference.add_rig(copy.deepcopy(rig))
    for image in model.images.values():
        if image.has_pose:
            clean=pycolmap.Image(name=image.name,camera_id=image.camera_id,image_id=ids[image.name])
            reference.add_image_with_trivial_frame(clean,image.cam_from_world())
    return reference


def calibrated_database(database,camera):
    with closing(sqlite3.connect(database)) as db:
        actual=list(db.execute('SELECT camera_id,model,width,height FROM cameras'))
        expected=[(camera.camera_id,int(camera.model),camera.width,camera.height)]
        if actual!=expected:raise ValueError('Source RGB and reference camera pixel domains differ')
        db.execute('UPDATE cameras SET params=?,prior_focal_length=1 WHERE camera_id=?',
                   (np.asarray(camera.params,dtype='<f8').tobytes(),camera.camera_id))
        db.commit()


def restore_names(database, aliases):
    """Finish the write transaction and release SQLite before native triangulation."""
    with closing(sqlite3.connect(database)) as db, db:
        return rename_images(db, aliases)


def run(policy):
    import pycolmap
    verify_runtime()
    gpu=policy['physical_gpu']
    if gpu not in range(8) or os.environ.get('CUDA_VISIBLE_DEVICES')!=str(gpu):
        raise ValueError('Use the single existing GPU0-7 job lease')
    database=Path(policy['database_path']).resolve(strict=True)
    images=Path(policy['image_path']).resolve(strict=True)
    output=Path(policy['output_path']).resolve()
    root=database.parent/DIRECTORY
    if not root.is_dir() or (root/'receipt.json').exists():
        raise FileExistsError('New native wrapper workspace required; never replay a model')
    started=time.monotonic();timings={};binary=policy['native_binary']
    original_config=json.loads(Path(os.environ['OOOSPLAT_PIPELINE_CONFIG']).read_text())
    ba_config,main_config=ba_configurations(original_config)
    save(root/'learned-ba-config.json',ba_config)
    save(root/'native-main-ba-config.json',main_config)
    from runtime_phases import PhaseRecorder
    phase_clock = PhaseRecorder()

    def phase(name):
        from gpu_runtime import wait_for_gpu
        wait_for_gpu(os.environ)
        phase_clock.switch({
            'native-main':'main_mapping_ba','candidates':'image_retrieval',
            'features':'feature_extraction','matching':'neural_feature_matching',
            'verification':'geometry_verification','known-pose-seed':'mapping_ba',
            'mapper':'mapping_ba','triangulation':'mapping_ba','bundle-adjustment':'mapping_ba',
            'recapture-cache':'sfm_cache','complete':None,
        }[name])
        policy.update(stage=name,elapsed_seconds=time.monotonic()-started,phase_seconds=timings.copy())
        record(policy)
        print(PHASE_MARKER+name,file=sys.stderr,flush=True)

    from ooosplat_lease import slot
    def ba(label,argv,db,config=None,phase_name=None):
        stages={'known-pose-seed':'known_pose_seed','mapper':'continuation_mapper','triangulation':'final_triangulation',
                'global-ba':'final_ba','recapture-cache':'recapture_cache','small-native-main':'main_mapping_ba'}
        with slot(stages[label]) as card:
            return run_stage(label,argv,db,config,phase_name,card)
    def run_stage(label,argv,db,config,phase_name,gpu):
        if phase_name:phase(phase_name)
        argv=native_command(argv, os.environ)
        request=root/(label+'-request.json')
        save(request,{'command':argv,'database':str(db)})
        env=os.environ.copy();env.pop('LD_LIBRARY_PATH',None);env.pop('LD_PRELOAD',None)
        env.update(OOOSPLAT_COLMAP_BACKEND='ooosplat-060',GPU=str(gpu),
                   OOOSPLAT_PIPELINE_CONFIG=str(config or root/'learned-ba-config.json'))
        from runtime_resources import environment_slot
        with environment_slot(env,'sfm',on_wait=lambda:print(
                '[SplatCapture resources] waiting for '+label+' CPU/IO admission',flush=True)):
            tick=time.monotonic()
            env['SPLAT_RUNTIME_RESOURCE_OWNED']='sfm'
            with (root/(label+'.log')).open('x') as log:
                process=subprocess.Popen([sys.executable,str(Path(__file__)),'--ba',str(request)],
                                         env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
                for line in process.stdout:
                    log.write(line);print(line,end='',file=sys.stderr,flush=True)
                if process.wait()!=0:raise subprocess.CalledProcessError(process.returncode,argv)
            timings[label]=time.monotonic()-tick

    try:
        phase('native-main')
        if policy['main_map_receipt']:
            receipt=json.loads(Path(policy['main_map_receipt']).read_text())
            seed_root=Path(receipt['main_models_path']).resolve(strict=True)
        else:
            seed_root=root/'native-main';seed_root.mkdir()
            argv=[binary,*policy['upstream_mapper_arguments']]
            argv[argv.index('--output_path')+1]=str(seed_root)
            if '--Mapper.num_threads' not in argv:argv+=['--Mapper.num_threads','16']
            ba('small-native-main',argv,database,root/'native-main-ba-config.json')
        models=[(pycolmap.Reconstruction(p).num_reg_images(),p) for p in model_directories(seed_root)]
        if not models:raise ValueError('No actual main-map seed')
        _,seed_path=max(models,key=lambda row:row[0]);seed=pycolmap.Reconstruction(seed_path)
        multi=policy.get('photo_per_image_intrinsics',False)
        if not multi and len(seed.cameras)!=1:
            raise ValueError('Shared-intrinsics SfM requires one actual shared camera')
        camera=None if multi else next(iter(seed.cameras.values()))
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
            original_ids=dict(db.execute('SELECT name,image_id FROM images'))
            ids={value:key for key,value in original_ids.items()}
            verified=[(ids[p//2147483647],ids[p%2147483647]) for p, in db.execute('SELECT pair_id FROM two_view_geometries WHERE rows>0')]
        names=sorted(original_ids)
        if len(names)!=policy['prepared_images']:raise ValueError('Source inventory changed')
        aliases={name:'sp_'+name for name in names};aliased=root/'images';aliased.mkdir()
        for name in names:
            src=(images/name).resolve(strict=True)
            if not src.is_relative_to(images):raise ValueError('Image escapes the prepared dataset')
            os.link(src,aliased/aliases[name])
        candidate_profile=os.environ.get('OOOSPLAT_CANDIDATE_PROFILE')
        if candidate_profile and policy['main_map_receipt']:
            from ooosplat_sp_candidates import PROFILE as SP_PROFILE,candidates as propose
            if candidate_profile!=SP_PROFILE:raise ValueError('Unknown SP candidate experiment')
            phase('candidates')
            with slot('cpu_retrieval'):
                pairs,candidate_receipt=propose(database,names,policy['main_map_receipt'],binary,os.environ)
            timings['candidates']=candidate_receipt['retrieval_seconds']
            policy['candidate_policy']=candidate_receipt
        else:
            pairs=candidate_pairs(names,set(names),verified)
        pair_path=root/'pairs.txt'
        pair_path.write_text(''.join(f'{aliases[a]} {aliases[b]}\n' for a,b in pairs))
        features,matches=root/'features.h5',root/'matches.h5'
        descriptor=root/'feature-child.json'
        save(descriptor,{'images':str(aliased),'pairs':str(pair_path),'aliases':list(aliases.values())})
        for name,role in [('features','superpoint_extraction'),('matching','neural_feature_matching')]:
            phase(name)
            if name == 'matching' and policy['input_kind'] == 'images':
                from ooosplat_photo_masks import filter_features, native_photo_masks
                masks = native_photo_masks(database)
                if masks is not None:
                    policy['learned_foreground_masks'] = filter_features(features, aliases, masks)
            with slot(role):
                tick=time.monotonic()
                subprocess.run([sys.executable,str(Path(__file__)),'--feature-child',name,str(descriptor)],check=True)
            timings[name]=time.monotonic()-tick
        from learned_observation_audit import RUNTIME
        for directory in [RUNTIME/'python-deps',RUNTIME/'lightglue',RUNTIME/'hloc']:
            sys.path.insert(0,str(directory))
        from hloc import reconstruction,triangulation
        phase('verification')
        from runtime_resources import environment_slot
        import_started=time.monotonic()
        learned=root/'learned.db'
        if multi:
            image_ids=new_learned_database(database,learned,aliases)
        else:
            reconstruction.create_empty_db(learned)
            reconstruction.import_images(aliased,learned,pycolmap.CameraMode.SINGLE,
                image_list=list(aliases.values()),options={'camera_model':'SIMPLE_RADIAL'})
            image_ids=reconstruction.get_image_ids(learned)
        with pycolmap.Database.open(learned) as db:
            triangulation.import_features(image_ids,db,features)
            triangulation.import_matches(image_ids,db,pair_path,matches)
        import_seconds=time.monotonic()-import_started
        # PyCOLMAP's verifier has no exposed thread-count option in the pinned
        # build. Bound concurrent verifiers with the SAME CPU/IO admission as
        # native mapper/BA, rather than letting six all-core pools overlap.
        with slot('cpu_verification'), environment_slot(os.environ,'sfm',on_wait=lambda:print(
                '[SplatCapture resources] waiting for verification CPU/IO admission',flush=True)):
            tick=time.monotonic()
            if multi:
                verify_once(learned,pair_path,None,root,pycolmap,photo_cameras=posed_cameras(seed))
            else:
                verify_once(learned,pair_path,camera,root,pycolmap)
            learned_ids=restore_names(learned, aliases)
            timings['verification']=import_seconds+time.monotonic()-tick
        reference=pose_reference(seed,learned_ids,pycolmap)
        pose_root=root/'pose-only-reference';pose_root.mkdir();reference.write(pose_root)
        learned_seed=root/'learned-seed';learned_seed.mkdir()
        argv=known_pose_arguments(binary,learned,images,pose_root,learned_seed)+['--Mapper.random_seed','42']
        ba('known-pose-seed',argv,learned,phase_name='known-pose-seed')
        model=pycolmap.Reconstruction(learned_seed);audit_seed(reference,model,multi=multi)
        with closing(sqlite3.connect(learned.as_uri()+'?mode=ro',uri=True)) as db:
            seed_feature_identity(registered(model),db)
        if not model.points3D:raise ValueError('Main-map poses/calibration provide no valid learned-feature 3D tracks')
        models_root=root/'models';models_root.mkdir()
        mapper=command_options(binary,learned,images,learned_seed,models_root)
        mapper[mapper.index('--Mapper.ba_global_function_tolerance')+1]='0.000001'
        ba('mapper',mapper,learned,phase_name='mapper')
        candidates=[(model_stats(pycolmap.Reconstruction(p)),p) for p in model_directories(models_root)]
        valid=[row for row in candidates if row[0]['finite_usable']]
        if not valid:raise ValueError('No finite SP/LightGlue continuation')
        _,selected=max(valid,key=lambda row:row[0]['registered_images'])
        triangulated,final=root/'triangulated',root/'final-ba';triangulated.mkdir();final.mkdir()
        commands=final_commands(binary,learned,images,selected,triangulated,final)
        commands[0]+=['--Mapper.random_seed','42']
        ba('triangulation',commands[0],learned,phase_name='triangulation')
        ba('global-ba',commands[1],learned,phase_name='bundle-adjustment')
        model=pycolmap.Reconstruction(final);before=camera_state(model)
        cleanup=official_filter(model,pycolmap);assert_camera_state(before,camera_state(model))
        if not model_stats(model)['finite_usable']:raise ValueError('Final ordinary map has invalid geometry')
        model.write(final)

        if os.environ.get("OOOSPLAT_BUILD_RECAPTURE_CACHE") == "1":
            # A native reshoot extracts SIFT. Never let it index SP point2D rows.
            # Build a separate SIFT cache in these SAME final poses/calibration;
            # training/export still use the unchanged SP result below.
            phase('recapture-cache')
            if candidate_profile and policy['main_map_receipt']:
                from ooosplat_sp_candidates import cache_links
                with slot('recapture_anchor_matching'):
                    links=cache_links(database,names,set(receipt['selected_files']),binary,os.environ)
                timings['recapture-sift-anchor-links']=links['seconds']
                policy['recapture_anchor_links']=links
            cache_db=root/'recapture.db'
            with (closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as src,
                  closing(sqlite3.connect(cache_db)) as dst):
                src.backup(dst)
            if multi:
                with closing(sqlite3.connect(cache_db)) as db, db:
                    apply_calibration(db,posed_cameras(model))
            else:
                final_camera=next(iter(model.cameras.values()));calibrated_database(cache_db,final_camera)
            cache_reference=pose_reference(model,original_ids,pycolmap)
            cache_poses=root/'recapture-poses';cache_poses.mkdir();cache_reference.write(cache_poses)
            cache_model=root/'recapture-model';cache_model.mkdir()
            argv=known_pose_arguments(binary,cache_db,images,cache_poses,cache_model)+['--Mapper.random_seed','42']
            ba('recapture-cache',argv,cache_db)
            cached=pycolmap.Reconstruction(cache_model);cache_check=audit_seed(cache_reference,cached,multi=multi)
            with closing(sqlite3.connect(cache_db.as_uri()+'?mode=ro',uri=True)) as db:
                cache_check.update(seed_feature_identity(registered(cached),db))
            if not model_stats(cached)['finite_usable']:raise ValueError('Recapture-compatible cache is not finite')
            policy.update(cache_feature_family='sift',
                          recapture_cache={'database': str(cache_db), 'model': str(cache_model), 'audit': cache_check})
        output.mkdir(exist_ok=True)
        if any(output.iterdir()):raise FileExistsError('Native mapper output must be empty')
        destination=output/'0';destination.mkdir();model.write(destination)
        policy.update(status='complete',main_seed=str(seed_path),candidate_pairs=len(pairs),
                      registered_images=model.num_reg_images(),sfm_points=len(model.points3D),cleanup=cleanup,
                      training_feature_family='superpoint',
                      source_frames_removed=False,source_backfill=False,phase_seconds=timings.copy())
        phase('complete')
    except BaseException as error:
        policy.update(status='failed',error={'type':type(error).__name__,'message':str(error)})
        record(policy);raise
    finally:
        phase_clock.close()


def finalize(project):
    """After all exports, activate the coherent native SIFT cache atomically.

    The SP model used to train/render is retained separately, not discarded.
    Caller runs before cache registry admission/publication and while leased.
    """
    project=Path(project).resolve(strict=True);root=project/'work/colmap'/DIRECTORY
    receipt=json.loads((root/'receipt.json').read_text())
    if receipt.get('status')!='complete' or receipt.get('cache_activated'):
        raise ValueError('Cache finalization requires one successful new ordinary job')
    if Path(receipt['database_path']).resolve()!=project/'work/colmap/database.db':
        raise ValueError('Cache activation belongs to another project')
    canonical=project/'work/colmap';cache=receipt['recapture_cache']
    if not cache['audit']['all_seed_image_ids_names_cameras_and_feature_rows_verified']:
        raise ValueError('Recapture feature axis was not validated')
    (canonical/'sparse').rename(root/'training-sparse')
    target=canonical/'sparse';target.mkdir()
    shutil.copytree(Path(cache['model']),target/'0')
    (canonical/'database.db').rename(root/'original-native-sift.db')
    shutil.copy2(cache['database'],canonical/'database.db')
    receipt.update(cache_activated=True,cache_activation_time=time.time(),
                   training_sparse_retained=str(root/'training-sparse'),
                   original_sift_database_retained=str(root/'original-native-sift.db'))
    record(receipt)
    return {'training_features':'superpoint','recapture_features':'sift',
            'same_final_poses_and_calibration':True,'trained_ply_unchanged':True}


if __name__=='__main__':
    if len(sys.argv)==4 and sys.argv[1]=='--feature-child':
        descriptor=Path(sys.argv[3])
        root=descriptor.parent
        data=json.loads(descriptor.read_text())
        configure_offline_hloc()
        from hloc import extract_features,match_features
        features=root/'features.h5'
        if sys.argv[2]=='features':
            extract_features.main(copy.deepcopy(extract_features.confs['superpoint_inloc']),
                Path(data['images']),image_list=data['aliases'],feature_path=features,as_half=False)
        elif sys.argv[2]=='matching':
            from ooosplat_feature_reuse import PROFILE,match
            profile=os.environ.get('OOOSPLAT_FEATURE_REUSE_PROFILE')
            conf=copy.deepcopy(match_features.confs['superpoint+lightglue'])
            if not profile:
                match_features.main(conf,Path(data['pairs']),features,matches=root/'matches.h5')
            elif profile==PROFILE:
                match(conf,Path(data['pairs']),features,matches=root/'matches.h5',receipt=root/'feature-reuse.json')
            else:
                raise ValueError('Feature reuse profile mismatch')
        else:
            raise ValueError('Unknown feature role')
    elif len(sys.argv)==3 and sys.argv[1]=='--ba':
        from ooosplat_060_ba import run as run_ba
        request=json.loads(Path(sys.argv[2]).read_text());run_ba(request['command'],Path(request['database']))
    else:run(json.loads(Path(sys.argv[1]).read_text()))
