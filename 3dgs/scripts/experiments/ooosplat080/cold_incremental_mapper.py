"""Private all-view native incremental SfM, without a pose/landmark seed.

Reuse an immutable completed native-SIFT database, including its explicitly
calibrated camera prior and verified observations. Do NOT import any source
camera pose or 3D point. This isolates seeded continuation from independent
incremental mapping, not full cold-video preprocessing or Nerfstudio parity.
Production, source inputs, App and platform remain read-only.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from artifact_io import digest,save
from compare_hloc_geometry import observation_context
from global_viewgraph_benchmark import snapshot_database,table_fingerprints
from learned_seed_mapper import native_option_preflight
from post_ba_cleanup import official_filter
from refinement_benchmark import EXPERIMENTS,lease,production_identity,status,validate_source_state
from seeded_mapper_benchmark import command_options,final_commands,model_directories,model_stats,worker_ba


def cold_mapper_arguments(binary,database,images,output):
    command=command_options(binary,database,images,'NO_POSE_SEED',output)
    index=command.index('--input_path')
    del command[index:index+2]
    command[command.index('--Mapper.ba_global_function_tolerance')+1]='0.000001'
    return command


def check_source_records(complete,report):
    if not complete.get('production_identity_unchanged') or report.get('mapping_feature_family')!='native_sift':
        raise ValueError('Use a completed immutable native-SIFT verification attempt')
    if report.get('input_images',0)<2:
        raise ValueError('Missing explicit source image inventory')


def assert_no_absolute_pose_prior(snapshot):
    if snapshot.get('pose_priors',{}).get('rows')!=0:
        raise ValueError('This control requires an explicitly empty pose_priors table')


def main():
    import pycolmap
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('source','runtime-repo','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--source-unit',required=True)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    args=parser.parse_args()
    started=time.monotonic()
    source=args.source.resolve(strict=True);root=args.output.resolve()
    if source.parent!=EXPERIMENTS or root.parent!=EXPERIMENTS or root.exists():
        raise ValueError('Use a NEW private data1 attempt')
    if os.environ.get('CUDA_VISIBLE_DEVICES')!=str(args.gpu) or os.environ.get('CUDA_DEVICE_ORDER')!='PCI_BUS_ID':
        raise ValueError('Expose only the explicitly leased physical GPU')
    state=subprocess.check_output(['systemctl','--user','show',args.source_unit,
        '-p','LoadState','-p','MainPID','-p','ActiveState','-p','Result'],text=True)
    validate_source_state(dict(line.split('=',1) for line in state.splitlines() if '=' in line))
    completed=json.loads((source/'complete.json').read_text())
    report=json.loads((source/'report.json').read_text())
    check_source_records(completed,report)
    if (source/'failure.json').exists():raise ValueError('The source did not finish cleanly')
    inputs=json.loads((source/'input-identity.json').read_text())
    source_job=Path(json.loads((source/'intent.json').read_text())['source'])
    project,_=observation_context(inputs,source_job)
    images=project/'work/colmap_frames'
    inspected=[source/'complete.json',source/'report.json',source/'input-identity.json',source/'intent.json',
        source/'database-snapshot.json',source/'database.db',source/'calibrated-verification.json']
    hashes={**inputs['source_hashes'],**{str(p):digest(p) for p in inspected}}
    if hashes!={p:digest(Path(p)) for p in hashes}:raise ValueError('An original input changed')
    verification=json.loads((source/'calibrated-verification.json').read_text())
    if verification.get('official_verification_profile')!='native' or verification['options']!={'ransac':{'random_seed':42}}:
        raise ValueError('The source is not the exact controlled native verification')
    runtime=args.runtime_repo.resolve(strict=True);sys.path.insert(0,str(runtime/'scripts'))
    from ooosplat_060_runtime import configuration
    from ooosplat_engine import verify_colmap
    engines=verify_colmap(configuration({}))
    before=production_identity();root.mkdir()
    for directory in ('tmp','models','triangulated','final-ba','sfm','xdg/cache','xdg/config','xdg/data'):
        (root/directory).mkdir(parents=True)
    database=root/'database.db'
    command=cold_mapper_arguments(engines['binary'],database,images,root/'models')
    finals=final_commands(engines['binary'],database,images,root/'models',root/'triangulated',root/'final-ba')
    finals[0]+=['--Mapper.random_seed','42']
    environment=os.environ.copy();environment['LD_LIBRARY_PATH']=engines['library_path']
    native_option_preflight(engines['binary'],[command,*finals],environment,root/'native-option-preflight.json')
    snapshot=snapshot_database(source/'database.db',database)
    expected=json.loads((source/'database-snapshot.json').read_text())['prepared_tables']
    if snapshot!=expected:raise ValueError('Source observations differ from completed native verification')
    assert_no_absolute_pose_prior(snapshot)
    with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
        names=[name for name, in db.execute('SELECT name FROM images')]
    if set(names)!=set(inputs['ordered_images']) or len(names)!=report['input_images']:
        raise ValueError('Source database does not cover the exact complete RGB inventory')
    save(root/'database-snapshot.json',{'source':str(source/'database.db'),'prepared_tables':snapshot,
        'all_source_database_tables_identical':True})
    save(root/'input-identity.json',{**inputs,'source_hashes':hashes,
        'candidate_mapping_feature_family':'native_sift','learned_features_used_for_candidate_mapping':False})
    save(root/'intent.json',{'time':time.time(),'source':str(source_job),'source_attempt':str(source),'gpu':args.gpu,
        'source_poses_imported':False,'source_landmarks_imported':False,'source_calibration_prior_reused':True,
        'native_mapping_from_scratch':True,'feature_matching_and_verification_reused':True,
        'source_code_sha256':{p.name:digest(p) for p in Path(__file__).parent.glob('*.py')}})
    phases={}
    try:
        with lease(args.gpu) as queued:
            status(root,'all-view-independent-incremental-mapping')
            phases['mapper']=worker_ba(root,command,database,runtime,args.gpu)
            candidates=[{'path':str(p),**model_stats(pycolmap.Reconstruction(p))} for p in model_directories(root/'models')]
            usable=[r for r in candidates if r['finite_usable']]
            if not usable:raise RuntimeError('No finite native incremental map')
            selected=max(usable,key=lambda row:row['registered_images'])
            save(root/'mapper-result.json',{'candidates':candidates,'selected':selected,
                'other_components_not_silently_merged':True})
            finals=final_commands(engines['binary'],database,images,Path(selected['path']),root/'triangulated',root/'final-ba')
            finals[0]+=['--Mapper.random_seed','42']
            for phase,argv in zip(('triangulation','global-ba'),finals):
                status(root,phase)
                phases[phase]=worker_ba(root,argv,database,runtime,args.gpu,phase=phase)
        model=pycolmap.Reconstruction(root/'final-ba')
        filtered=official_filter(model,pycolmap);model.write(root/'sfm')
        save(root/'post-ba-cleanup.json',filtered)
        if not model_stats(model)['finite_usable']:raise RuntimeError('Invalid native reconstruction')
        with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
            if table_fingerprints(db)!=snapshot:raise ValueError('Native mapping changed input observations')
        if hashes!={p:digest(Path(p)) for p in hashes}:raise ValueError('An original source changed')
        after=production_identity()
        save(root/'report.json',{'input_images':len(names),**model_stats(model),'phase_seconds':phases,
            'registered_names':sorted(im.name for im in model.images.values() if im.has_pose),
            'mapping_feature_family':'native_sift','native_mapping_from_scratch':True,
            'source_geometry_imported':False,'source_poses_imported':False,'source_landmarks_imported':False,
            'source_calibration_prior_reused':True,'main_seed_reused':False,'source_frames_removed':False,
            'full_training':False,'visual_quality_accepted':None,'summary':model.summary()})
        save(root/'complete.json',{'time':time.time(),'elapsed_active_seconds':time.monotonic()-started-queued,
            'queue_seconds':queued,'prior_feature_matching_and_calibrated_verification_reused':True,
            'cold_video_end_to_end':False,'production_before':before,'production_after':after,
            'production_identity_unchanged':before==after})
        status(root,'completed')
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':main()
