"""Single-use two-case cold-video speed/coverage regression; never production."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from artifact_io import save
from plain_performance import PROFILE,VARIABLE
from refinement_benchmark import EXPERIMENTS,production_identity

CASES=[('312','65ec5a2c9c5140fcaad6b0f9a37cdc64',1),
       ('311','0cb0aab48fea423ca3cda2a11455b11d',2)]


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--preflight',type=Path,required=True)
    a=p.parse_args();code=Path(__file__).resolve().parent;runtime=code.parents[2]
    frozen=runtime.parent
    if frozen.parent!=EXPERIMENTS or 'plain_speed' not in frozen.name:
        raise ValueError('Launch only the new isolated, frozen speed experiment')
    pre=json.loads(a.preflight.read_text())
    if not (pre['same_accepted_graph'] and pre['same_other_tables'] and pre['source_database_unchanged']
            and pre['gpu_selection']['gpu_index']==0 and pre['production_identity_unchanged']):
        raise ValueError('Actual equivalence/GPU preflight must pass first')
    intent=frozen/'speed-launch-intent.json'
    if intent.exists():raise FileExistsError('Never replay a launch intent, including a partial launch')
    for case,_,_ in CASES:
        for kind in ('','_model'):
            if (EXPERIMENTS/f'task{case}_plain_full{kind}_v5_20261114').exists():
                raise FileExistsError('Preserve old/partial experiment roots')
    identity=production_identity()
    save(intent,{'time':time.time(),'cases':CASES,'production_before':identity,'profile':PROFILE,
        'inputs':'original MP4 only','old_intermediate_cache_reuse':False,'cpu_quota':'none',
        'main_matching_threads':32,'mapper_threads':16,'selected_frames':1200,'main_frames':500,
        'brush_iterations':15000,'brush_max_splats':1000000,'brush_max_resolution':1920})
    env=os.environ.copy();run=Path('/run/user')/str(os.getuid())
    env.update(XDG_RUNTIME_DIR=str(run),DBUS_SESSION_BUS_ADDRESS=f'unix:path={run}/bus')
    registry={}
    def start(unit,argv,gpu,timeout):
        command=['systemd-run','--user','--unit='+unit,'--property=MemoryMax=64G',
                 '--property=CPUAccounting=yes','--property=MemoryAccounting=yes',
                 '--property=RuntimeMaxSec='+str(timeout),'--setenv=CUDA_VISIBLE_DEVICES='+str(gpu),
                 '--setenv=CUDA_DEVICE_ORDER=PCI_BUS_ID','--setenv=OPENBLAS_NUM_THREADS=1',
                 '--setenv=OMP_NUM_THREADS=8','--setenv=OMP_THREAD_LIMIT=32',
                 '--setenv='+VARIABLE+'='+PROFILE,
                 '/data/3dgs/venvs/worldmirror-refine/bin/python',*argv]
        subprocess.run(command,env=env,check=True,timeout=30)
        raw=subprocess.check_output(['systemctl','--user','show',unit,'-p','MainPID','-p','InvocationID',
                                     '-p','ActiveState','-p','CPUQuotaPerSecUSec'],env=env,text=True)
        state=dict(line.split('=',1) for line in raw.splitlines() if '=' in line)
        if state['ActiveState']!='active' or int(state['MainPID'])<=0 or state['CPUQuotaPerSecUSec']!='infinity':
            raise RuntimeError('New invocation is not active/unthrottled; do not replay intent')
        return state
    for case,native,gpu in CASES:
        source=EXPERIMENTS/f'task{case}_plain_full_v5_20261114'
        prepunit=f'splat-task{case}-plain-speed-preparation-v5-20261114.service'
        prep=start(prepunit,[str(code/'cold_video_prepare.py'),'--original-job',
            '/data1/3dgs/3dgs_app/jobs/'+native,'--output',str(source),'--gpu',str(gpu),
            '--runtime-repo',str(runtime)],gpu,18000)
        for _ in range(200):
            if source.is_dir():break
            time.sleep(.1)
        else:raise RuntimeError('Fresh preparation did not create its new source root; do not replay')
        preparation={'root':str(source),'unit':prepunit,'gpu':gpu,'original_native':native,**prep}
        save(frozen/f'speed-preparation-{case}.json',preparation)
        output=EXPERIMENTS/f'task{case}_plain_full_model_v5_20261114'
        unit=f'splat-task{case}-plain-speed-model-v5-20261114.service'
        state=start(unit,[str(code/'full_video_plain_benchmark.py'),'--source',str(source),'--output',str(output),
                         '--runtime-repo',str(runtime),'--preparation-unit',prepunit,
                         '--preparation-invocation',prep['InvocationID'],'--gpu',str(gpu)],gpu,43200)
        entry={'root':str(output),'unit':unit,'source':str(source),'original_native':native,'gpu':gpu,
               'preparation':preparation,**state}
        save(frozen/f'speed-model-{case}.json',entry);registry[case]=entry
    save(frozen/'speed-registry.json',registry)
    print(json.dumps(registry),flush=True)


if __name__=='__main__':main()
