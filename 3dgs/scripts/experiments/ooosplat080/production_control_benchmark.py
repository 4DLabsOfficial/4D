"""Private plain-method generalization on retained COMPLETED video controls.

Never dispatches/reruns a platform job or writes to a control. Reuses the exact
selected RGB/main map; learns fresh SP/LG observations. Not cold end-to-end.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from artifact_io import digest,save
from auxiliary_feature_map import candidate_pairs
from cameras import timestamp_probe_command
from learned_observation_audit import verified_runtime,configure_offline_hloc,RUNTIME
from global_viewgraph_benchmark import snapshot_database,table_fingerprints
from refinement_benchmark import EXPERIMENTS,lease,production_identity,status,execute
from plain_performance import enabled as speed_enabled, verify_once

CODE=Path(__file__).resolve().parent
JOBS=Path('/data1/3dgs/3dgs_app/jobs')


def canonical_inventory(names,selected):
    """Bind decoded frame ordinals; never infer timestamps from an average FPS."""
    indices={}
    for name in names:
        match=re.fullmatch(r'frame_(\d+)\.jpg',name)
        if not match:
            raise ValueError('Unknown canonical original-frame naming')
        indices[name]=int(match[1])
    if len(indices)!=len(names) or len(set(indices.values()))!=len(names) or set(indices.values())!=set(selected):
        raise ValueError('Selected source ordinals do not exactly match the original RGB inventory')
    return indices


def timeline(indices,frames):
    pts=[float(frame['best_effort_timestamp_time']) for frame in frames]
    if len(pts)<2 or any(b<a for a,b in zip(pts,pts[1:])):
        raise ValueError('Invalid full original presentation timeline')
    tail=frames[-1].get('duration_time') or frames[-1].get('pkt_duration_time')
    duration=pts[-1]-pts[0]+(float(tail) if tail else pts[-1]-pts[-2])
    timestamps={name:pts[index]-pts[0] for name,index in indices.items()}
    if duration<=0 or any(t<0 or t>=duration for t in timestamps.values()):
        raise ValueError('Selected frame outside the full video timeline')
    return timestamps,duration


def prepare(source,root,gpu,*,fresh=False):
    import pycolmap
    if root.exists() or root.parent!=EXPERIMENTS or source.parent!=(EXPERIMENTS if fresh else JOBS):
        raise ValueError('Use NEW private output and an exact retained production job')
    before=production_identity()
    if fresh:
        preparation_path=source/'complete-native-preparation.json'
        prepared=json.loads(preparation_path.read_text())
        checkpoint=prepared['checkpoint']
        project=Path(checkpoint['project']).resolve(strict=True)
        if (checkpoint['job']!=str(source) or checkpoint['stage']!='native-main-prepared-not-final-reconstruction'
                or prepared['native_full_job_completed'] is not False or not prepared['production_identity_unchanged']
                or prepared['intermediate_caches_reused']):
            raise ValueError('Not a newly completed original-video preparation stage')
        input_count=checkpoint['prepared_images']
    else:
        native=json.loads((source/'ooosplat-result.json').read_text())
        summary=json.loads((source/'summary.json').read_text())
        project=Path(native['projectPath']).resolve(strict=True)
        if native['registeredImages']!=summary['registered_images']:
            raise ValueError('Control native/summary identity mismatch')
        if summary['quality']!='balanced' or summary['iterations']!=15000 or summary['gaussians']!=1000000:
            raise ValueError('Use the same standard 15K/1M control budget')
        input_count=native['inputImages']
    if not project.is_relative_to(source):
        raise ValueError('Source project outside its exact input job')
    images=project/'work/colmap_frames'
    names=sorted(p.name for p in images.iterdir() if p.is_file())
    plan_path=source/'dynamic-frame-plan.json'
    plan=json.loads(plan_path.read_text())
    indices=canonical_inventory(names,plan['selected_source_indices'])
    if len(names)!=input_count or len(names)!=1200:
        raise ValueError('Expected full exact original 1200 selected RGBs')
    video=source/'source/input.mp4'
    if digest(video)!=plan['source_sha256']:
        raise ValueError('Original video differs from the selected-frame plan')
    database=project/'work/colmap/database.db'
    with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        ids=dict(db.execute('SELECT image_id,name FROM images'))
        if set(ids.values())!=set(names):
            raise ValueError('Control feature database RGB inventory differs')
        verified=[(ids[p//2147483647],ids[p%2147483647]) for p, in db.execute('SELECT pair_id FROM two_view_geometries WHERE rows>0')]
    pairs=candidate_pairs(names,set(names),verified)
    models=project/'work/colmap/splatcapture-main-first/main_sparse'
    candidates=[(pycolmap.Reconstruction(p).num_reg_images(),p) for p in sorted(models.iterdir()) if (p/'images.bin').is_file()]
    if not candidates:
        raise ValueError('Original main-map seed absent')
    seed_count,seed=max(candidates,key=lambda item:item[0])
    root.mkdir()
    save(root/'intent.json',{'source':str(source),'time':time.time(),'gpu':gpu,
        'completed_control_read_only':not fresh,'research_only_weights':True,'cold_video_end_to_end':fresh})
    timings={}
    tick=time.monotonic()
    status(root,'source-identity-and-full-timeline')
    frames=json.loads(subprocess.check_output(timestamp_probe_command(video),text=True))['frames']
    stamps,duration=timeline(indices,frames)
    if len(frames)!=plan['decoded_total_frames']:
        raise ValueError('Actual decoded inventory differs from retained source plan')
    aliases={name:'sp_'+name for name in names}
    alias_images=root/'images'
    alias_images.mkdir()
    rgb={}
    for name in names:
        rgb[name]=digest(images/name)
        os.link(images/name,alias_images/aliases[name])
    if fresh:
        binding={'source_preparation':str(preparation_path),'source_observation_model':str(seed),
            'source_reference_registered_images':seed_count,'source_reference_is_partial_main_map':True}
        metadata=[preparation_path,source/'native-main-preparation.json',source/'intent.json']
    else:
        control=root/'control-receipt.json'
        artifact_paths={'model.ply':source/'results/model.ply','model.mp4':source/'results/trajectory_color.mp4'}
        save(control,{'job':str(source),'native':native,'summary':summary,'completed_control_read_only':True,
            'artifacts':{name:{'path':str(p),'bytes':p.stat().st_size,'sha256':digest(p)} for name,p in artifact_paths.items()}})
        binding={'source_completion':str(control)}
        metadata=[source/'ooosplat-result.json',source/'summary.json',control]
    paths=[*metadata,source/'ooosplat-training-config.json',plan_path,database,video,
           *sorted(seed.glob('*.bin')),*[images/name for name in names]]
    hashes={str(p):digest(p) for p in paths}
    pairs_path=root/'pairs.txt'
    with pairs_path.open('x') as stream:
        stream.write(''.join(f'{aliases[a]} {aliases[b]}\n' for a,b in pairs))
    timings['source_identity_and_timeline']=time.monotonic()-tick
    features,matches=root/'features.h5',root/'matches.h5'
    sfm=root/'sfm'
    sfm.mkdir()
    verified_runtime()
    with lease(gpu) as waited:
        configure_offline_hloc()
        from hloc import extract_features,match_features,reconstruction,triangulation
        for phase,fun in [
            ('fresh-superpoint',lambda:extract_features.main(copy.deepcopy(extract_features.confs['superpoint_inloc']),
                alias_images,image_list=list(aliases.values()),feature_path=features,as_half=False)),
            ('fresh-lightglue',lambda:match_features.main(copy.deepcopy(match_features.confs['superpoint+lightglue']),
                pairs_path,features,matches=matches))]:
            status(root,phase)
            t=time.monotonic()
            fun()
            timings[phase]=time.monotonic()-t
        status(root,'official-hloc-database-import')
        t=time.monotonic()
        learned=sfm/'database.db'
        reconstruction.create_empty_db(learned)
        reconstruction.import_images(alias_images,learned,pycolmap.CameraMode.SINGLE,
            image_list=list(aliases.values()),options={'camera_model':'SIMPLE_RADIAL'})
        image_ids=reconstruction.get_image_ids(learned)
        with pycolmap.Database.open(learned) as db:
            triangulation.import_features(image_ids,db,features)
            triangulation.import_matches(image_ids,db,pairs_path,matches)
        timings['database_import']=time.monotonic()-t
        status(root,'official-calibrated-hloc-verification' if speed_enabled() else 'official-initial-hloc-geometric-verification')
        t=time.monotonic()
        if speed_enabled():
            calibration=pycolmap.Reconstruction(seed)
            if len(calibration.cameras)!=1:
                raise ValueError('Single shared main-map calibration required')
            verify_once(learned,pairs_path,next(iter(calibration.cameras.values())),root,pycolmap)
        else:
            triangulation.estimation_and_geometric_verification(learned,pairs_path,verbose=True)
        timings['single_calibrated_verification' if speed_enabled() else 'initial_official_hloc_verification']=time.monotonic()-t
    for p in (features,matches,learned,pairs_path):
        hashes[str(p)]=digest(p)
    if speed_enabled():
        receipt=root/'single-calibrated-verification.json'
        hashes[str(receipt)]=digest(receipt)
    if hashes!={p:digest(Path(p)) for p in hashes} or rgb!={name:digest(alias_images/alias) for name,alias in aliases.items()}:
        raise ValueError('Read-only control/cache identity changed')
    save(root/'input-identity.json',{**binding,'observation_project_path':str(project),
        'source_observation_database':str(database),'source_video':str(video),'source_video_sha256':plan['source_sha256'],
        'duration':duration,'frame_timestamps':stamps,'ordered_images':names,'original_rgb_sha256':rgb,
        'learned_observation_database':str(learned),'learned_image_name_by_model_image':aliases,
        'feature_cache_path':str(features),'match_cache_path':str(matches),'source_hashes':hashes})
    after=production_identity()
    save(root/'complete.json',{'production_identity_unchanged':before==after,'production_before':before,'production_after':after,
        'stage':'fresh learned observation preparation ONLY; not geometry/training completion',
        'input_images':len(names),'candidate_pairs':len(pairs),'seed_model':str(seed),'seed_registered':seed_count,
        'phase_seconds':timings,'queue_seconds':waited,'elapsed_active_seconds':time.monotonic()-tick-waited,
        'reused_original_selection_main_map_and_sift_pair_proposals':not fresh,'cold_video_end_to_end':fresh})
    status(root,'completed-feature-preparation')
    return seed


def prepare_reused(source,origin,root):
    """Complete the missing initial HLOC verification on a NEW DB snapshot.

    The original plain reference already passed official HLOC verification
    before calibrated re-verification. COLMAP normally clears raw pairs below
    min_num_inliers (15); a never-verified raw cache has not been normalized.
    Do not weaken the calibrated verifier's immutable-table assertion.
    """
    if origin.parent!=EXPERIMENTS or root.exists() or root.parent!=EXPERIMENTS:
        raise ValueError('Reuse only an explicit completed private cache, into a NEW directory')
    complete=json.loads((origin/'complete.json').read_text())
    intent=json.loads((origin/'intent.json').read_text())
    inputs=json.loads((origin/'input-identity.json').read_text())
    if not complete['production_identity_unchanged'] or Path(intent['source'])!=source:
        raise ValueError('Feature cache belongs to another source or did not finish')
    if inputs['source_hashes']!={p:digest(Path(p)) for p in inputs['source_hashes']}:
        raise ValueError('Completed feature cache has changed')
    before=production_identity()
    root.mkdir()
    save(root/'intent.json',{'source':str(source),'time':time.time(),'reused_feature_preparation':str(origin),
        'official_initial_hloc_verification_required':True,'original_cache_modified':False})
    (root/'sfm').mkdir()
    learned=root/'sfm/database.db'
    snapshot_database(Path(inputs['learned_observation_database']),learned)
    import pycolmap
    verified_runtime()
    for directory in [RUNTIME/'python-deps',RUNTIME/'lightglue',RUNTIME/'hloc']:
        sys.path.insert(0,str(directory))
    from hloc import triangulation
    minimum=pycolmap.TwoViewGeometryOptions().min_num_inliers
    with sqlite3.connect(learned) as db:
        fingerprints=table_fingerprints(db)
        strong=list(db.execute('SELECT * FROM matches WHERE rows>=? ORDER BY pair_id',(minimum,)))
        weak=db.execute('SELECT count(*) FROM matches WHERE rows>0 AND rows<?',(minimum,)).fetchone()[0]
    status(root,'official-initial-hloc-geometric-verification')
    started=time.monotonic()
    triangulation.estimation_and_geometric_verification(learned,origin/'pairs.txt',verbose=True)
    elapsed=time.monotonic()-started
    with sqlite3.connect(learned) as db:
        after=table_fingerprints(db)
        if {k:v for k,v in fingerprints.items() if k not in {'matches','two_view_geometries'}}!={
            k:v for k,v in after.items() if k not in {'matches','two_view_geometries'}}:
            raise ValueError('Initial official verification changed cameras or detector identities')
        if strong!=list(db.execute('SELECT * FROM matches WHERE rows>=? ORDER BY pair_id',(minimum,))):
            raise ValueError('Official initial verification altered a supported raw match')
        if db.execute('SELECT count(*) FROM matches WHERE rows>0 AND rows<?',(minimum,)).fetchone()[0]:
            raise ValueError('Initial verification did not complete official weak-pair normalization')
    hashes=inputs['source_hashes'].copy()
    hashes.update({str(p):digest(p) for p in [learned,origin/'complete.json',origin/'input-identity.json',origin/'intent.json']})
    save(root/'input-identity.json',{**inputs,'learned_observation_database':str(learned),'source_hashes':hashes})
    after_identity=production_identity()
    save(root/'complete.json',{**complete,'production_before':before,'production_after':after_identity,
        'production_identity_unchanged':before==after_identity,'phase_seconds':{'initial_official_hloc_verification':elapsed},
        'original_feature_preparation':str(origin),'reused_fresh_feature_phase_seconds':complete['phase_seconds'],
        'elapsed_active_seconds':elapsed,'queue_seconds':0.,'official_min_num_inliers':minimum,
        'official_cleared_weak_raw_pairs':weak,'supported_raw_matches_unchanged':True,
        'old_feature_cache_unchanged':inputs['source_hashes']=={p:digest(Path(p)) for p in inputs['source_hashes']}})
    status(root,'completed-feature-preparation')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--prefix',required=True)
    p.add_argument('--runtime-repo',type=Path,required=True)
    p.add_argument('--reuse-feature-source',type=Path)
    p.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    a=p.parse_args()
    if not re.fullmatch(r'task(?:315|313|312|311)_plain_v[0-9]+_20261114',a.prefix) or os.environ.get('CUDA_VISIBLE_DEVICES')!=str(a.gpu):
        raise ValueError('Explicit private case and owned GPU required')
    root=EXPERIMENTS/a.prefix
    if root.exists():
        raise FileExistsError('Never replay a completed or in-flight experiment')
    root.mkdir()
    source=a.source.resolve(strict=True)
    features,geometry,training=[EXPERIMENTS/(a.prefix+'_'+suffix) for suffix in ('features','geometry','training')]
    save(root/'intent.json',{'source':str(source),'gpu':a.gpu,'time':time.time(),'prefix':a.prefix,
        'production_before':production_identity(),'code_sha256':{f.name:digest(f) for f in CODE.glob('*.py')}})
    env=os.environ.copy()
    try:
        # Separate interpreter releases inference CUDA memory before native BA.
        preparation=([sys.executable,str(Path(__file__)),'prepare-reused',str(source),str(a.reuse_feature_source),str(features)]
            if a.reuse_feature_source else [sys.executable,str(Path(__file__)),'prepare',str(source),str(features),str(a.gpu)])
        execute(root,'feature-preparation',preparation,env,7200)
        feature_receipt=json.loads((features/'complete.json').read_text())
        execute(root,'plain-geometry',[sys.executable,str(CODE/'learned_seed_mapper.py'),'--source',str(features),
            '--seed-model',feature_receipt['seed_model'],'--runtime-repo',str(a.runtime_repo),'--output',str(geometry),
            '--gpu',str(a.gpu),'--mapper-function-tolerance','0.000001','--experimental-caspar-min-keypoints','1000000',
            '--reverify-calibration','--post-ba-cleanup','--verification-seed','42'],env,14400)
        native=json.loads((source/'ooosplat-result.json').read_text())
        evidence=root/'geometry-comparison.json'
        execute(root,'geometry-comparison',[sys.executable,str(CODE/'compare_hloc_geometry.py'),'--source',str(source),
            '--source-model',str(Path(native['projectPath'])/'work/colmap/sparse/0'),
            '--new',str(geometry),'--output',str(evidence)],env,3600)
        execute(root,'full-model',[sys.executable,str(CODE/'hloc_training_benchmark.py'),'--source',str(source),
            '--geometry',str(geometry),'--geometry-evidence',str(evidence),'--runtime-repo',str(a.runtime_repo),
            '--output',str(training),'--gpu',str(a.gpu)],env,14400)
        save(root/'complete.json',{'features':str(features),'geometry':str(geometry),'training':str(training),'time':time.time(),
            'production_unchanged':json.loads((root/'intent.json').read_text())['production_before']==production_identity(),
            'platform_mutated':False,'online_results_preserved':True})
        status(root,'completed')
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='prepare':
        prepare(Path(sys.argv[2]),Path(sys.argv[3]),int(sys.argv[4]))
    elif len(sys.argv)>1 and sys.argv[1]=='prepare-fresh':
        prepare(Path(sys.argv[2]),Path(sys.argv[3]),int(sys.argv[4]),fresh=True)
    elif len(sys.argv)>1 and sys.argv[1]=='prepare-reused':
        prepare_reused(Path(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]))
    else:
        main()
