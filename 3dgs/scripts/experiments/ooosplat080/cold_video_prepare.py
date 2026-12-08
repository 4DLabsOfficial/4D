#!/usr/bin/env python3
"""Fresh original MP4 -> online Best-N/decoding/SIFT/main-map checkpoint.

Private experiment stage only. The native engine boundary intentionally ends
the preparation CLI before its old all-view registration/Brush. No prior
frame plan, images, features, matches, poses, or Gaussian model is imported.
The completed checkpoint is NOT a completed native reconstruction result.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

PRODUCTION=Path('/data1/3dgs/projects/gsplat-recapture-gpu-ba-20261106/3dgs')
BASE=Path('/data1/3dgs/3dgs_experiments')
BOUNDARY='SPLAT_PRIVATE_NATIVE_PREPARATION_ROOT'


def digest(path):
    sha=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(8*1024*1024),b''):sha.update(block)
    return sha.hexdigest()


def save(path,d):
    with path.open('x') as stream:json.dump(d,stream,indent=2,allow_nan=False)


def is_preparation_boundary(args):
    return bool(args and args[0]=='mapper' and '--input_path' not in args
        and not any(value in {'-h','--help','--version'} for value in args))


def engine():
    from ooosplat_matching import option_value
    args=sys.argv[1:]
    root=Path(os.environ[BOUNDARY]).resolve(strict=True)
    if root.parent!=BASE or not re.fullmatch(r'task(?:315|313|312|311)_plain_full_v[0-9]+_20261114',root.name):
        raise ValueError('Preparation boundary must stay in its new private job')
    if is_preparation_boundary(args):
        database=Path(option_value(args,'--database_path')).resolve(strict=True)
        images=Path(option_value(args,'--image_path')).resolve(strict=True)
        receipt=database.parent/'splatcapture-main-first/receipt.json'
        if not database.is_relative_to(root/'job/ooosplat') or not images.is_relative_to(root/'job/ooosplat'):
            raise ValueError('Mapper checkpoint is outside this newly prepared input')
        actual=json.loads(receipt.read_text())
        if actual.get('status')!='complete' or actual['database_path']!=str(database):
            raise ValueError('Fresh initial native main map is incomplete')
        with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
            count=db.execute('SELECT count(*) FROM images').fetchone()[0]
        checkpoint={'job':str(root),'project':str(database.parent.parent.parent),'image_path':str(images),
            'database_path':str(database),'main_receipt':str(receipt),'main_models_path':actual['main_models_path'],
            'prepared_images':count,'time':time.time(),'stage':'native-main-prepared-not-final-reconstruction',
            'fresh_original_video':True,'reused_intermediate_data':False,'intercepted_mapper_arguments':args}
        save(root/'native-main-preparation.json',checkpoint)
        print('SPLAT_PRIVATE_NATIVE_PREPARATION_COMPLETE; expected stage boundary before all-view mapper',file=sys.stderr,flush=True)
        raise SystemExit(90)
    from ooosplat_engine import main
    main()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--original-job',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    p.add_argument('--runtime-repo',type=Path,default=PRODUCTION)
    args=p.parse_args()
    root=args.output.resolve()
    source=args.original_job.resolve(strict=True)
    if root.parent!=BASE or root.exists() or source.parent!=Path('/data1/3dgs/3dgs_app/jobs'):
        raise ValueError('Use original MP4 from an exact completed job and NEW private output')
    runtime_repo=args.runtime_repo.resolve(strict=True)
    speed=os.environ.get('SPLAT_PLAIN_SPEED_PROFILE')
    if speed and (not runtime_repo.is_relative_to(BASE) or speed!='main-gpu-single-verification-v1'):
        raise ValueError('Performance changes require a private immutable runtime')
    sys.path.insert(0,str(runtime_repo/'scripts'))
    from ooosplat_large import ANALYSIS_PYTHON
    from ooosplat_video_preprocess import configure_environment
    from refinement_benchmark import lease,production_identity,status
    original_command=json.loads((source/'ooosplat-command.json').read_text())
    cli=Path(original_command['command'][0]).resolve(strict=True)
    original=source/'source/input.mp4'
    source_sha=digest(original)
    root.mkdir()
    (root/'source').mkdir()
    video=root/'source/input.mp4'
    os.link(original,video)
    if digest(video)!=source_sha:raise ValueError('Original raw MP4 identity mismatch')
    save(root/'intent.json',{'source':str(video),'source_sha256':source_sha,'original_online_job':str(source),
        'time':time.time(),'gpu':args.gpu,'fresh_video_pipeline':True,'intermediate_caches_reused':False,
        'raw_mp4_bytes_unchanged':True,'cli':str(cli),'cli_sha256':digest(cli)})
    before=production_identity()
    (root/'job').mkdir()
    env={k:v for k,v in os.environ.items() if k in {'PATH','USER','LOGNAME','LANG','LC_ALL','TZ'}}
    env.update(GPU=str(args.gpu),CUDA_VISIBLE_DEVICES=str(args.gpu),CUDA_DEVICE_ORDER='PCI_BUS_ID',
        OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='8',OMP_THREAD_LIMIT='32',MKL_NUM_THREADS='1',RUST_LOG='error',
        PYTHONPATH=str(runtime_repo/'scripts'),OOOSPLAT_COLMAP_BACKEND='ooosplat-060',
        OOOSPLAT_SFM_PROFILE='seed42-bounded-v1',OOOSPLAT_MATCHING_PROFILE='adaptive-candidates-v1',
        OOOSPLAT_BA_PROFILE='upstream-060-v1',OOOSPLAT_LARGE_DATASET_PROFILE='stage5-two-level-500-v1',
        OOOSPLAT_PROCESSING_PROFILE='upstream-small-improved-large-v1',
        OOOSPLAT_MAIN_MAP_MATCHING_PROFILE='exhaustive-then-sequential-v1',OOOSPLAT_MAIN_MAP_IMAGES='500',
        OOOSPLAT_LIGHTGLUE_PROFILE='same-sift-verified-rescue-v1',
        OOOSPLAT_QUALITY='balanced',OOOSPLAT_DYNAMIC_FRAME_PROFILE='sharp-frames-best-n-2000-v1')
    # Use the real service's complete nonsecret engine configuration, not a
    # guessed subset. Missing runtime paths must fail before decoding a video.
    worker_pid=subprocess.check_output(['systemctl','show','gsplat-ooosplat-worker.service','-p','MainPID','--value'],text=True).strip()
    live=dict(item.split('=',1) for item in Path('/proc',worker_pid,'environ').read_text().split('\0') if '=' in item)
    engine_config={key:value for key,value in live.items() if key.startswith('OOOSPLAT_')
                   and not any(word in key.upper() for word in ['TOKEN','PASSWORD','SECRET','ACCESS_KEY'])}
    env.update(engine_config)
    env.update(GPU=str(args.gpu),CUDA_VISIBLE_DEVICES=str(args.gpu),OOOSPLAT_QUALITY='balanced')
    if speed:
        env['SPLAT_PLAIN_SPEED_PROFILE']=speed
    from ooosplat_lightglue import configuration as lightglue_configuration
    lightglue_configuration(env)
    from ooosplat_geometry_runtime import verify_geometry_runtime
    verify_geometry_runtime(env,runtime_repo)
    save(root/'actual-engine-configuration.json',{'source':'running service nonsecret OOOSPLAT configuration',
        'values':engine_config,'before_video_decoding_preflight':True})
    env[BOUNDARY]=str(root)
    configure_environment(env,video=True,script=str(runtime_repo/'scripts/ooosplat_video_quality.py'))
    for key in ['OOOSPLAT_VIDEO_CLARITY_PROFILE','OOOSPLAT_VIDEO_CLARITY_SCRIPT','OOOSPLAT_VIDEO_CLARITY_PYTHON']:
        env.pop(key,None)
    for key,name in [('XDG_CACHE_HOME','cache'),('XDG_CONFIG_HOME','config'),('XDG_DATA_HOME','data')]:
        target=root/'xdg'/name;target.mkdir(parents=True);env[key]=str(target)
    # Configuration is a recipe, never a precomputed image/model cache.
    configuration=json.loads((source/'ooosplat-training-config.json').read_text())
    if configuration['brushProfiles']['balanced']['maxSplats']!=1000000 or configuration['shared']['bridgeTriggerRatio']!=0:
        raise ValueError('Expected original standard budget and no source backfill')
    save(root/'ooosplat-training-config.json',configuration)
    env['OOOSPLAT_PIPELINE_CONFIG']=str(root/'ooosplat-training-config.json')
    if speed:
        from plain_performance import main_gpu_configuration
        save(root/'main-gpu-config.json',main_gpu_configuration(configuration))
        env['OOOSPLAT_PIPELINE_CONFIG']=str(root/'main-gpu-config.json')
    engines=root/'job/engines';engines.mkdir()
    for name in ['ffmpeg','ffprobe']:
        shutil.copy2(shutil.which(name),engines/name)
    for relative in ['linux/colmap/bin/colmap','linux/brush/brush_app']:
        target=engines/relative;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(Path(__file__),target);target.chmod(0o755)
    from ooosplat_060_runtime import configuration as runtime_configuration
    runtime=runtime_configuration({})
    tree=Path(runtime['binary']).parents[1]/'lib/colmap/vocab_tree_faiss_flickr100K_words256K.bin'
    target=engines/'linux/colmap/lib/colmap'/tree.name;target.parent.mkdir(parents=True);shutil.copy2(tree,target)
    shutil.copy2(runtime_repo/'third_party/ooosplat/engines/manifest.linux.json',engines/'manifest.linux.json')
    plan=root/'dynamic-frame-plan.json'
    durations={}
    try:
        with lease(args.gpu) as waited:
            started=time.monotonic()
            status(root,'fresh-original-video-best-n')
            tick=time.monotonic()
            with (root/'fresh-selection.log').open('x') as log:
                subprocess.run([ANALYSIS_PYTHON,str(runtime_repo/'scripts/ooosplat_sharp_frames.py'),str(video),str(plan)],
                    env=env,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=3600)
            durations['fresh_original_video_selection']=time.monotonic()-tick
            env['OOOSPLAT_DYNAMIC_FRAME_PLAN']=str(plan)
            command=[str(cli),'--engine-dir',str(engines),'generate',str(video),'--projects-root',str(root/'job/ooosplat'),'--quality','balanced']
            save(root/'fresh-native-command.json',{'argv':command,'time':time.time()})
            status(root,'fresh-decoding-sift-main-map-and-matching')
            tick=time.monotonic()
            with (root/'fresh-native.log').open('x') as log:
                native=subprocess.run(command,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=14400)
            durations['fresh_native_preparation']=time.monotonic()-tick
            checkpoint=root/'native-main-preparation.json'
            if not checkpoint.is_file() or native.returncode==0:
                raise RuntimeError(f'No intentional completed preparation boundary; native exit {native.returncode}')
            data=json.loads(checkpoint.read_text())
            if data['job']!=str(root) or data['stage']!='native-main-prepared-not-final-reconstruction':
                raise ValueError('Incorrect native preparation checkpoint')
            after=production_identity()
            save(root/'complete-native-preparation.json',{'time':time.time(),'phase_seconds':durations,
                'queue_seconds':waited,'elapsed_active_seconds':time.monotonic()-started,'checkpoint':data,
                'native_cli_expected_boundary_exit':native.returncode,'native_full_job_completed':False,
                'production_identity_unchanged':before==after,'production_before':before,'production_after':after,
                'intermediate_caches_reused':False,'original_mp4_sha256':source_sha})
            status(root,'native-preparation-completed-not-final-model')
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    if Path(sys.argv[0]).name in {'colmap','brush_app'}:engine()
    else:main()
