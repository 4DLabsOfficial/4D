"""Real 2-GPU feature/matching + 1-GPU mapping phase-boundary regression."""
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path('/data/3dgs/3dgs_experiments/stage4_validation_20260926')
BASE = Path('/data/3dgs/3dgs_experiments/worldmirror_train_compare_20260926')
command = json.loads((BASE/'register64.command.json').read_text())
command[2] = str(ROOT/'scripts/register_scene_frames.py')
for option, value in [('--work-dir', ROOT/'train64_split_registration'),
                      ('--dataset-dir', ROOT/'train64_split_dataset')]:
    if value.exists():
        raise SystemExit(f'Refusing to overwrite {value}')
    command[command.index(option)+1] = str(value)
environment = os.environ.copy()
environment.update(CUDA_DEVICE_ORDER='PCI_BUS_ID', OMP_NUM_THREADS='8',
    OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1',
    LD_LIBRARY_PATH='/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/lib:'
    '/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/thirdparty:'
    '/data/3dgs/conda_envs/colmap4/lib:/data/3dgs/conda_envs/gsplat-ppisp/lib:'
    '/data/3dgs/conda_envs/gsplat-ppisp/targets/x86_64-linux/lib')
results = {}
for phase in ('features', 'matching', 'mapping'):
    local = command.copy()
    local += ['--phase', phase, '--ba-gpu-index', '0']
    local[local.index('--gpu-index')+1] = '0' if phase == 'mapping' else '0,1'
    devices = '4' if phase == 'mapping' else '4,5'
    (ROOT/f'split-{phase}-command.json').write_text(json.dumps(local, indent=2))
    (ROOT/'split-state.json').write_text(json.dumps({'stage': phase, 'results': results}, indent=2))
    start = time.monotonic()
    with (ROOT/f'split-{phase}.log').open('w') as log:
        result = subprocess.run(local, env=environment | {'CUDA_VISIBLE_DEVICES': devices},
                                stdout=log, stderr=subprocess.STDOUT, timeout=5400, check=False)
    results[phase] = {'exit_code': result.returncode, 'seconds': time.monotonic()-start, 'gpus': devices}
    if result.returncode:
        (ROOT/'split-state.json').write_text(json.dumps({'stage': 'failed', 'results': results}, indent=2))
        raise SystemExit(result.returncode)
(ROOT/'split-state.json').write_text(json.dumps({'stage': 'completed', 'results': results}, indent=2))
