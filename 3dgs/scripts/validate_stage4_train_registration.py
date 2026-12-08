"""Isolated real Train64 regression; never writes the source experiment/job."""
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path('/data/3dgs/3dgs_experiments/stage4_validation_20260926')
BASE = Path('/data/3dgs/3dgs_experiments/worldmirror_train_compare_20260926')
command = json.loads((BASE/'register64.command.json').read_text())
command[2] = str(ROOT/'scripts/register_scene_frames.py')
for option, value in [('--work-dir', ROOT/'train64_registration'),
                      ('--dataset-dir', ROOT/'train64_dataset')]:
    if value.exists():
        raise SystemExit(f'Refusing to overwrite {value}')
    command[command.index(option)+1] = str(value)
environment = os.environ.copy()
environment.update(CUDA_DEVICE_ORDER='PCI_BUS_ID', CUDA_VISIBLE_DEVICES='4',
    OMP_NUM_THREADS='8', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1',
    LD_LIBRARY_PATH='/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/lib:'
    '/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/thirdparty:'
    '/data/3dgs/conda_envs/colmap4/lib:/data/3dgs/conda_envs/gsplat-ppisp/lib:'
    '/data/3dgs/conda_envs/gsplat-ppisp/targets/x86_64-linux/lib')
(ROOT/'train64-command.json').write_text(json.dumps(command, indent=2))
start = time.monotonic()
with (ROOT/'train64.log').open('w') as log:
    try:
        result = subprocess.run(command, env=environment, stdout=log,
                                stderr=subprocess.STDOUT, timeout=5400, check=False)
        report = {'exit_code': result.returncode, 'seconds': time.monotonic()-start}
    except subprocess.TimeoutExpired:
        report = {'exit_code': 124, 'seconds': time.monotonic()-start, 'error': 'timeout'}
(ROOT/'train64-state.json').write_text(json.dumps(report, indent=2))
raise SystemExit(report['exit_code'])
