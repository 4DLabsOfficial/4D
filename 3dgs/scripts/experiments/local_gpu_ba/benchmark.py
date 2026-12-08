"""Private original-307 A/B: only local Ceres versus local Caspar changes.

No platform dispatch or production service writes. Both full cases use the
same frozen branch, original video, online recipe and normal upstream solver
defaults. A small synthetic probe establishes compatibility, not quality.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

SCRIPTS=Path(__file__).resolve().parents[2]
REPO=SCRIPTS.parent
sys.path[:0]=[str(SCRIPTS),str(SCRIPTS/'experiments/ooosplat080')]
BASE=Path('/data1/3dgs/3dgs_experiments/local_gpu_ba_307_20261115')
SOURCE=BASE/'original-307.mp4'
SOURCE_SHA='0c9c0b3b491c0491bf95cce2b07db05d398350e6c6579c82ea6c8425367f5846'
RELEASE=Path('/data1/3dgs/projects/gsplat-sp-retrieval-release-20261115/3dgs')


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(8*1024*1024),b''):h.update(block)
    return h.hexdigest()


def save(path,value):
    with Path(path).open('x') as f:json.dump(value,f,indent=2,allow_nan=False)


def lease_gpu():
    gpu=os.environ['GPU']
    if gpu not in {'1','2'} or os.environ.get('CUDA_VISIBLE_DEVICES')!=gpu:
        raise ValueError('Use exactly the existing GPU1/2 task lease; never GPU6/7')
    return gpu


def production_identity():
    result={}
    for name in ['gsplat-api.service','gsplat-ooosplat-worker.service']:
        text=subprocess.check_output(['systemctl','show',name,'-p','MainPID','-p','ActiveState','-p','WorkingDirectory'],text=True)
        result[name]=dict(line.split('=',1) for line in text.splitlines() if '=' in line)
    if any(v['ActiveState']!='active' or v['WorkingDirectory']!=str(RELEASE) for v in result.values()):
        raise ValueError('Production identity changed; inspect, never restart it')
    return result


def online_environment(gpu):
    """Read current worker defaults without persisting secrets or changing it."""
    before=production_identity();pid=before['gsplat-ooosplat-worker.service']['MainPID']
    actual=dict(x.split('=',1) for x in Path('/proc',pid,'environ').read_text().split('\0') if '=' in x)
    env=os.environ.copy();env.update({k:v for k,v in actual.items() if k.startswith('OOOSPLAT_')})
    env.pop('OOOSPLAT_LOCAL_BA_PROFILE',None)
    env.update(GPU=gpu,CUDA_VISIBLE_DEVICES=gpu,CUDA_DEVICE_ORDER='PCI_BUS_ID',
        OOOSPLAT_QUALITY='balanced',OOOSPLAT_COLMAP_BACKEND='ooosplat-060',
        OMP_NUM_THREADS='8',OPENBLAS_NUM_THREADS='1',
        SPLAT_RUNTIME_RESOURCE_ROOT='/data1/3dgs/3dgs_app/runtime-resources',
        SPLAT_RUNTIME_SFM_SLOTS='2',SPLAT_RUNTIME_DOWNLOAD_SLOTS='2',
        SPLAT_RUNTIME_PRIORITY_NS=str(time.time_ns()),
        SPLAT_RUNTIME_TIMING_DB=str(BASE/'private-timing.db'))
    assert env['OOOSPLAT_CANDIDATE_PROFILE']=='main-temporal-retrieval-v1'
    assert env['OOOSPLAT_PLAIN_SFM_PROFILE']=='plain-seeded-superpoint-lightglue-v1'
    return env,before


def probe():
    from learned_observation_audit import configure_offline_hloc
    configure_offline_hloc()
    import cv2
    import numpy as np
    import pycolmap
    from hloc import reconstruction
    from ooosplat_060_ba import run as run_ba
    from ooosplat_060_runtime import configuration
    gpu=lease_gpu();env,before=online_environment(gpu)
    root=BASE/'probe-v2';root.mkdir(exist_ok=False)
    env.update(JOB_ID='private-local-ba-probe',SPLAT_PLAIN_SPEED_PROFILE='main-gpu-single-verification-v1')
    config=REPO/'third_party/ooosplat/config/pipeline-optimization.json'
    env['OOOSPLAT_PIPELINE_CONFIG']=str(config)
    binary=configuration(env)['binary'];images=root/'images';images.mkdir()
    rng=np.random.default_rng(42);points=rng.uniform([-.5,-.6,3.],[.5,.6,5.],(160,3))
    names=[f'probe_{i:03}.png' for i in range(10)];xy={}
    for i,name in enumerate(names):
        camera=points-np.array([-1.+2*i/9,0,0]);uv=400*camera[:,:2]/camera[:,2:]+[320,240]
        assert (uv>0).all() and (uv[:,0]<640).all() and (uv[:,1]<480).all()
        xy[name]=(uv+rng.normal(0,.03,uv.shape)).astype('float32')
        image=np.full((480,640,3),100,dtype='uint8')
        for x,y in uv:cv2.circle(image,(round(x),round(y)),2,(200,180,150),-1)
        assert cv2.imwrite(str(images/name),image)
    database=root/'synthetic.db';reconstruction.create_empty_db(database)
    reconstruction.import_images(images,database,pycolmap.CameraMode.SINGLE,image_list=names,
                                 options={'camera_model':'SIMPLE_RADIAL'})
    ids=reconstruction.get_image_ids(database)
    pairs=[(a,b) for i,a in enumerate(names) for b in names[i+1:]]
    with pycolmap.Database.open(database) as db:
        for name in names:
            db.write_keypoints(ids[name],xy[name])
        # This geometric fixture supplies exact 2D correspondences directly.
        # No detector/matcher runs, so do not fabricate descriptors or depend
        # on version-specific FeatureDescriptors import APIs.
        indices=np.column_stack([np.arange(160),np.arange(160)]).astype('uint32')
        for a,b in pairs:db.write_matches(ids[a],ids[b],indices)
    with sqlite3.connect(database) as db:
        db.execute('UPDATE cameras SET params=?,prior_focal_length=1',
                   (np.array([400,320,240,0],dtype='<f8').tobytes(),));db.commit()
    path=root/'pairs.txt';path.write_text(''.join(f'{a} {b}\n' for a,b in pairs))
    pycolmap.verify_matches(database,path,options={'ransac':{'random_seed':42}})
    result={}
    for mode in ['cpu-local','gpu-local']:
        target=root/mode;target.mkdir();dbpath=target/'upstream-main-map.db'
        with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as source,sqlite3.connect(dbpath) as dest:source.backup(dest)
        out=target/'models';out.mkdir();selected=env.copy()
        if mode=='gpu-local':selected['OOOSPLAT_LOCAL_BA_PROFILE']='caspar-local-v1'
        os.environ.clear();os.environ.update(selected)
        argv=[binary,'mapper','--database_path',str(dbpath),'--image_path',str(images),
              '--output_path',str(out),'--Mapper.random_seed','42','--Mapper.num_threads','8',
              '--Mapper.ba_local_num_images','6']
        tick=time.monotonic();log=target/'mapper.log'
        with log.open('x') as f:
            stdout,stderr=os.dup(1),os.dup(2)
            try:os.dup2(f.fileno(),1);os.dup2(f.fileno(),2);audit=run_ba(argv,dbpath)
            finally:os.dup2(stdout,1);os.dup2(stderr,2);os.close(stdout);os.close(stderr)
        candidates=[pycolmap.Reconstruction(p) for p in out.iterdir() if p.is_dir() and (p/'cameras.bin').is_file()]
        model=max(candidates,key=lambda m:m.num_reg_images())
        assert model.num_reg_images()==10 and all(np.isfinite(p.xyz).all() for p in model.points3D.values())
        effective=audit['effective_arguments'];expected='CASPAR' if mode=='gpu-local' else 'CERES'
        assert effective[effective.index('--Mapper.ba_local_backend')+1]==expected
        assert not audit['retried_ceres'] and audit['exit_code']==0
        result[mode]={'seconds':time.monotonic()-tick,'registered':model.num_reg_images(),
                      'points':model.num_points3D(),'audit':audit}
    assert production_identity()==before
    save(root/'complete.json',{'time':time.time(),'cases':result,'production_unchanged':True,
         'synthetic_compatibility_only':True,'not_a_runtime_or_quality_benchmark':True})
    print(json.dumps({'probe_passed':True,'synthetic_only':True}),flush=True)


def run_case(label):
    import numpy as np
    from plyfile import PlyData
    import zipfile
    from ooosplat_060_ba import LOCAL_GPU_PROFILE
    gpu=lease_gpu();assert gpu=={'cpu-local-v1':'1','gpu-local-v1':'2'}[label]
    assert (BASE/'probe-v2/complete.json').is_file(),'Require real local-GPU compatibility before full test'
    root=BASE/label;root.mkdir(exist_ok=False);env,before=online_environment(gpu)
    assert SOURCE.stat().st_size==1143253435 and digest(SOURCE)==SOURCE_SHA
    if label=='gpu-local-v1':env['OOOSPLAT_LOCAL_BA_PROFILE']=LOCAL_GPU_PROFILE
    env['JOB_ID']='private-local-ba-307-'+label
    job=root/'job';job.mkdir()
    save(root/'intent.json',{'time':time.time(),'case':label,'gpu':gpu,'source':str(SOURCE),
        'source_sha256':SOURCE_SHA,'source_video_bytes':SOURCE.stat().st_size,'whole_original_video':True,
        'repo':str(REPO),'commit':subprocess.check_output(['git','-C',str(REPO),'rev-parse','HEAD'],text=True).strip(),
        'frames':1200,'main':500,'iterations':15000,'max_gaussians':1000000,'max_resolution':1920,
        'local_backend':'CASPAR' if label=='gpu-local-v1' else 'CERES','global_backend':'CASPAR',
        'old_frames_features_matches_sfm_or_model_reused':False,
        'randomness_and_backend_native_default_iterations_not_claimed_bitwise_equal':True,
        'production_before':before})
    save(root/'ready.json',{'time':time.time()})
    deadline=time.monotonic()+90
    while not all((BASE/name/'ready.json').is_file() for name in ['cpu-local-v1','gpu-local-v1']):
        if time.monotonic()>deadline:raise TimeoutError('Paired full-video peer was not admitted')
        time.sleep(.1)
    tick=time.monotonic();save(root/'started.json',{'time':time.time()})
    try:
        with (root/'pipeline.log').open('x') as f:
            subprocess.run(['/data/3dgs/conda_envs/gsplat-service/bin/python','-u',str(SCRIPTS/'ooosplat_pipeline.py'),
                            str(SOURCE),str(job)],env=env,stdout=f,stderr=subprocess.STDOUT,check=True)
        pipeline_seconds=time.monotonic()-tick
        summary=json.loads((job/'summary.json').read_text());native=json.loads((job/'ooosplat-result.json').read_text())
        project=Path(native['projectPath']);ba=[]
        for path in (project/'work/colmap').rglob('splatcapture-ba-060.json'):
            for item in json.loads(path.read_text()):
                argv=item['effective_arguments'];assert not item['retried_ceres'] and item['exit_code']==0
                if '--Mapper.ba_local_backend' in argv:
                    expected='CASPAR' if label=='gpu-local-v1' else 'CERES'
                    assert argv[argv.index('--Mapper.ba_local_backend')+1]==expected
                ba.append(item)
        assert len(ba)>=4,'Missing actual BA execution evidence'
        save(root/'ba-audit.json',ba)
        assert summary['gaussians']==1000000 and summary['iterations']==15000
        results=job/'results'
        export=time.monotonic()
        with (root/'sog-export.log').open('x') as f:
            subprocess.run(['/data/3dgs/conda_envs/gsplat-service/bin/python',str(SCRIPTS/'ooosplat_sog.py'),
                            '--no-tty','--overwrite','--gpu','0',str(results/'model.ply'),str(results/'model.sog')],
                           env=env,stdout=f,stderr=subprocess.STDOUT,check=True)
        sog_seconds=time.monotonic()-export
        vertex=PlyData.read(results/'model.ply')['vertex'].data
        assert len(vertex)==1000000 and all(np.isfinite(vertex[n]).all() for n in vertex.dtype.names)
        with zipfile.ZipFile(results/'model.sog') as z:assert z.testzip() is None
        video=results/'trajectory_color.mp4'
        subprocess.run(['ffmpeg','-hide_banner','-nostdin','-v','error','-i',str(video),'-f','null','-'],check=True)
        files={n:p for n,p in [('model.ply',results/'model.ply'),('model.sog',results/'model.sog'),
             ('model.mp4',video),('summary.json',job/'summary.json'),
             ('render-metrics.json',results/'trajectory_color.metrics.json')]}
        waited=0.;ledger=BASE/'private-timing.db'
        if ledger.is_file():
            with sqlite3.connect(ledger.as_uri()+'?mode=ro',uri=True) as db:
                waited=db.execute('SELECT COALESCE(SUM(finished-started),0) FROM runtime_waits WHERE job_id=? AND finished IS NOT NULL',
                                  (env['JOB_ID'],)).fetchone()[0]
        assert digest(SOURCE)==SOURCE_SHA
        after=production_identity()
        save(root/'complete.json',{'time':time.time(),'case':label,'registered':summary['registered_images'],
             'points':summary['sfm_points'],'gaussians':summary['gaussians'],'iterations':15000,
             'project':str(project),'pipeline_wall_seconds':pipeline_seconds,'cpu_admission_wait_seconds':waited,
             'pipeline_seconds_excluding_recorded_admission':pipeline_seconds-waited,
             'sog_seconds':sog_seconds,'source_sha_unchanged':True,'cold_original_video_algorithm':True,
             'cloud_network_and_platform_excluded':True,'production_identity_unchanged':before==after,
             'files':{n:{'path':str(p),'bytes':p.stat().st_size,'sha256':digest(p)} for n,p in files.items()},
             'ply_finite':True,'sog_crc_passed':True,'mp4_full_decode_passed':True})
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error),
             'elapsed_seconds':time.monotonic()-tick,'automatic_retry':False,'partial_outputs_preserved':True})
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('mode',choices=['probe-v2','cpu-local-v1','gpu-local-v1'])
    args=parser.parse_args()
    if args.mode=='probe-v2':probe()
    else:run_case(args.mode)
