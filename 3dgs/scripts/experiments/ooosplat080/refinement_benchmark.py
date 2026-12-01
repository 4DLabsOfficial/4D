"""Private full-budget regression of frozen-map SfM refinement.

Accepts explicit verified source identities, creates one NEW derived directory,
uses normal GPU leases, and never calls the platform or production services.
This reuses the source SfM; timings are not cold-video end-to-end timings.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from artifact_io import digest, save

EXPERIMENTS = Path('/data1/axzt/3dgs_experiments')
CODE = Path(__file__).resolve().parent


def load(path):
    return json.loads(path.read_text())


def checked_source(source, model, unit):
    record = load(source/'complete.json')
    state = subprocess.check_output(['systemctl','--user','show',unit,'-p','LoadState','-p','MainPID','-p','ActiveState','-p','Result'],text=True)
    fields = dict(line.split('=',1) for line in state.splitlines() if '=' in line)
    # Transient completed services may be garbage-collected. In that case
    # MainPID=0/Result=success are systemd defaults, NOT proof of successful work.
    validate_source_state(fields)
    native = load(source/'native-result.json')
    project = Path(native['projectPath']).resolve(strict=True)
    if not project.is_relative_to(source) or not model.resolve(strict=True).is_relative_to(project/'work/colmap'):
        raise ValueError('Source model is outside the source job')
    if record.get('native') != native:
        raise ValueError('Persisted source finalization does not bind the actual native result')
    for name in ['model.ply','model.sog','model.mp4']:
        artifact = record['artifacts'][name]
        path = Path(artifact['path']).resolve(strict=True)
        if not path.is_relative_to(source) or path.stat().st_size != artifact['bytes'] or digest(path) != artifact['sha256']:
            raise ValueError('Source finalized artifacts differ from their persisted receipt')
    return native, project, record


def validate_source_state(fields):
    if fields.get('LoadState') == 'not-found':
        # A missing handle is authoritative stopped state; successful source
        # identity must then come from the completed, fully hashed artifacts.
        return 'collected_handle_requires_persisted_artifact_verification'
    if not (fields.get('LoadState') == 'loaded' and fields.get('MainPID') == '0'
            and fields.get('ActiveState') == 'inactive' and fields.get('Result') == 'success'):
        raise ValueError('Source job is running, failed, or has no authoritative stopped state')
    return 'loaded_successful_terminal_handle'


def child_environment(runtime, root, gpu, profile):
    env = {key:value for key,value in os.environ.items() if key in {'PATH','USER','LOGNAME','LANG','LC_ALL','TZ'}}
    env.update(GPU=str(gpu),CUDA_VISIBLE_DEVICES=str(gpu),CUDA_DEVICE_ORDER='PCI_BUS_ID',
        OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='8',OMP_THREAD_LIMIT='32',MKL_NUM_THREADS='1',
        OOOSPLAT_COLMAP_BACKEND='ooosplat-060',PYTHONPATH=str(runtime/'scripts'),
        SPLATCAPTURE_080_SFM_PROFILE=profile,SPLATCAPTURE_080_COMMAND_LOG=str(root/'training-engine-commands.jsonl'))
    return env


@contextmanager
def lease(gpu, max_wait=1800):
    if gpu not in {1,2,3,4}:
        raise ValueError('This benchmark reserves GPUs0/5 and forbids GPUs6/7')
    started = time.monotonic()
    while time.monotonic()-started < max_wait:
        with Path('/data1/axzt/3dgs_app/locks/scene-accuracy.lock').open('a') as shared, \
             Path(f'/data1/axzt/3dgs_app/stage5/gpu-locks/gpu-{gpu}.lock').open('a') as card:
            try:
                fcntl.flock(shared,fcntl.LOCK_SH|fcntl.LOCK_NB)
                fcntl.flock(card,fcntl.LOCK_EX|fcntl.LOCK_NB)
                used,util = subprocess.check_output(['nvidia-smi','-i',str(gpu),
                    '--query-gpu=memory.used,utilization.gpu','--format=csv,noheader,nounits'],text=True).strip().split(',')
                ready = int(used)<=512 and int(util)<=10
            except BlockingIOError:
                ready = False
            if ready:
                yield time.monotonic()-started
                return
        time.sleep(5)
    raise TimeoutError('No free requested GPU; no other workload stopped')


def status(root, phase):
    if root.exists():
        pending = root/'status.pending.json'
        pending.write_text(json.dumps({'time':time.time(),'phase':phase}))
        pending.replace(root/'status.json')


def execute(root, phase, command, env, timeout=1800):
    # First localization creates root itself to preserve its exclusive-create
    # contract. Logs live in the immutable attempt's control directory meanwhile.
    command_path = CODE/f'{root.name}-{phase}-command.json'
    log_path = CODE/f'{root.name}-{phase}.log'
    save(command_path,{'time':time.time(),'argv':command})
    status(root,phase)
    started = time.monotonic()
    with log_path.open('x') as log:
        subprocess.run(command,env=env,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=timeout)
    shutil.copy2(log_path,root/f'{phase}.log')
    shutil.copy2(command_path,root/f'{phase}-command.json')
    return time.monotonic()-started


def brush_arguments(source_arguments, source_dataset, dataset, results):
    args = source_arguments.copy()
    if args.count(str(source_dataset)) != 1:
        raise ValueError('Unexpected source Brush dataset argv')
    args[args.index(str(source_dataset))] = str(dataset)
    args[args.index('--export-path')+1] = str(results)
    args[args.index('--export-name')+1] = 'model.ply'
    for key,value in [('--total-train-iters','15000'),('--max-resolution','1920'),('--max-splats','1000000')]:
        if args[args.index(key)+1] != value:
            raise ValueError('Source is not the controlled 15K/1920/1M budget')
    return args


def production_identity():
    production = Path('/data1/axzt/projects/gsplat-recapture-gpu-ba-20261106/3dgs')
    return {'head':subprocess.check_output(['git','-C',str(production),'rev-parse','HEAD'],text=True).strip(),
        'services':subprocess.check_output(['systemctl','show','gsplat-api.service','gsplat-ooosplat-worker.service',
            '-p','Id','-p','MainPID','-p','ActiveState'],text=True)}


def pose_preparation(args, project, source, root, python):
    if args.pose_selection is not None:
        return 'pose_selection_import', [python, str(CODE/'select_consistent_map.py'),
            str(args.pose_selection), str(source), str(args.source_model), str(root)]
    return 'relocalization', [python, str(CODE/'relocalize_map.py'), str(args.source_model),
        str(project/'work/colmap/database.db'), str(source/'motion-audit-source-order.json'),
        str(root), '--control-model', str(project/'work/brush/dataset/sparse/0')]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ['source-root','source-model','output-root','runtime-repo']:
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--source-unit',required=True)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    parser.add_argument('--code-version',required=True)
    parser.add_argument('--pose-selection',type=Path, help='Opt-in verified independent-image binary selection; default remains original PnP experiment')
    args = parser.parse_args()
    root,source,runtime = args.output_root.resolve(),args.source_root.resolve(strict=True),args.runtime_repo.resolve(strict=True)
    if root.parent != EXPERIMENTS or root.exists() or not source.is_relative_to(EXPERIMENTS):
        raise ValueError('Use a NEW private direct data1 experiment; never replay a case')
    source_native,project,source_complete = checked_source(source,args.source_model,args.source_unit)
    sys.path.insert(0,str(runtime/'scripts'))
    from ooosplat_pipeline import PYCOLMAP,RENDER_PYTHON,pycolmap_environment
    identity = production_identity()
    if identity['head'] != 'dea5945e18200594e56143a1d08e99d5d2460a34':
        raise ValueError('Production baseline changed; audit before launching')
    started = time.monotonic()
    save(CODE/f'{root.name}-intent.json',{'time':time.time(),'source':str(source),'source_model':str(args.source_model),
        'source_unit':args.source_unit,'output':str(root),'physical_gpu':args.gpu,'source_version':args.code_version,
        'source_sha256':{p.name:digest(p) for p in CODE.glob('*.py')},'cold_sfm_replay':False})
    profile = load(source/'intent.json')['profile']
    env = child_environment(runtime,root,args.gpu,profile)
    cpu_env = env.copy()
    cpu_env['CUDA_VISIBLE_DEVICES'] = ''
    durations,waits = {},[]
    try:
        phase, command = pose_preparation(args, project, source, root, PYCOLMAP)
        durations[phase] = execute(root,phase,command,pycolmap_environment(cpu_env))
        shutil.copy2(CODE/f'{root.name}-intent.json',root/'benchmark-intent.json')
        durations['triangulation'] = execute(root,'triangulation',[PYCOLMAP,str(CODE/'refine_relocalized.py'),
            str(source),str(root),'triangulate'],pycolmap_environment(cpu_env))
        with lease(args.gpu) as waited:
            waits.append(waited)
            durations['ba'] = execute(root,'ba',[PYCOLMAP,str(CODE/'refine_relocalized.py'),str(source),str(root),'ba'],pycolmap_environment(env))
        durations['image_audit'] = execute(root,'image-audit',[RENDER_PYTHON,str(CODE/'motion_audit.py'),
            str(root/'cameras-ba.json'),str(source/'motion-audit-source-order.json'),str(root/'motion-ba.json')],cpu_env)
        job,results,dataset = root/'job',root/'job/results',root/'job/dataset'
        job.mkdir()
        results.mkdir()
        durations['dataset'] = execute(root,'same-rgb-dataset',[PYCOLMAP,str(CODE/'training_dataset.py'),
            str(root/'final-sparse'),str(project/'work/brush/dataset'),str(dataset)],pycolmap_environment(cpu_env))
        assert load(dataset/'dataset-identity.json')['all_rgb_hashes_equal_control']
        for name,directory in [('XDG_CACHE_HOME','cache'),('XDG_CONFIG_HOME','config'),('XDG_DATA_HOME','data')]:
            path = root/'training-xdg'/directory
            path.mkdir(parents=True)
            env[name] = str(path)
        entries = [json.loads(line) for line in (source/'engine-commands.jsonl').read_text().splitlines()]
        source_args = [row['effective_arguments'] for row in entries if row.get('engine')=='brush_app'
                       and '--total-train-iters' in row.get('effective_arguments',[])][-1]
        arguments = brush_arguments(source_args,project/'work/brush/dataset',dataset,results)
        wrapper = root/'brush_app'
        shutil.copy2(runtime/'scripts/ooosplat_080_engine.py',wrapper)
        wrapper.chmod(0o755)
        with lease(args.gpu) as waited:
            waits.append(waited)
            durations['train_including_transport'] = execute(root,'brush-training',['/usr/bin/python3',str(wrapper),*arguments],env)
            assert (results/'model.ply').is_file()
            durations['render'] = execute(root,'render',[RENDER_PYTHON,str(runtime/'scripts/ooosplat_render.py'),
                str(results/'model.ply'),str(root/'cameras-ba.json'),str(results/'model.mp4')],env)
            durations['sog'] = execute(root,'sog',['/data/axzt/conda_envs/gsplat-service/bin/python',
                str(runtime/'scripts/ooosplat_sog.py'),'--gpu','0',str(results/'model.ply'),str(results/'model.sog')],env)
        recorded = load(root/'intent.json')['source_hashes']
        assert recorded == {path:digest(Path(path)) for path in recorded}
        assert digest(Path(source_complete['artifacts']['model.ply']['path'])) == source_complete['artifacts']['model.ply']['sha256']
        ba = load(root/'ba-report.json')
        assert ba['registered_images']==source_native['registeredImages']
        after = production_identity()
        save(root/'complete.json',{'time':time.time(),'artifacts':{name:{'path':str(results/name),'bytes':(results/name).stat().st_size,
            'sha256':digest(results/name)} for name in ['model.ply','model.sog','model.mp4']},
            'registered_images':ba['registered_images'],'source':str(source),'source_version':args.code_version,
            'cold_sfm_replay':False,'source_geometry_reused_for_refinement':True,'same_rgb_as_control':True,
            'same_training_budget_as_control':True,'phase_seconds':durations,'queue_wait_seconds':sum(waits),
            'elapsed_seconds_excluding_queue':time.monotonic()-started-sum(waits),
            'production_before':identity,'production_after':after,'production_identity_unchanged':identity==after,
            'visual_quality_accepted':None})
        status(root,'completed')
    except BaseException as error:
        if root.exists() and not (root/'failure.json').exists():
            save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    main()
