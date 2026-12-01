"""Real isolated equivalence/probe test before any optimized full-video run."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import numpy as np
import pycolmap

from artifact_io import digest,save
from calibrated_verification import accepted_graph_fingerprint,verification_options
from global_viewgraph_benchmark import table_fingerprints
from learned_observation_audit import configure_offline_hloc,verified_runtime
from plain_performance import main_gpu_configuration,verify_once
from refinement_benchmark import EXPERIMENTS,lease,production_identity


def main():
    p=argparse.ArgumentParser()
    for name in ('source','output','runtime-repo','original-job'):
        p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    p.add_argument('--main-database',type=Path,required=True)
    a=p.parse_args();root=a.output.resolve();source=a.source.resolve(strict=True)
    if root.parent!=EXPERIMENTS or root.exists() or not source.is_relative_to(EXPERIMENTS):
        raise ValueError('Use a NEW private preflight only')
    root.mkdir();before=production_identity();inputs=json.loads((source/'input-identity.json').read_text())
    complete=json.loads((source/'complete.json').read_text());seed=pycolmap.Reconstruction(complete['seed_model'])
    camera=next(iter(seed.cameras.values()))
    original_db=source/'sfm/database.db';original_sha=digest(original_db)
    with sqlite3.connect(original_db.as_uri()+'?mode=ro',uri=True) as db:
        ids=dict(db.execute('SELECT image_id,name FROM images'))
        candidates=list(db.execute('SELECT pair_id,rows FROM matches ORDER BY pair_id'))
        weak=[r[0] for r in candidates if r[1]==0][:16]
        good=[r[0] for r in candidates if r[1]>0]
        chosen=sorted(set(weak+good[::max(1,len(good)//112)][:112]))
        with sqlite3.connect(root/'old.db') as dst:db.backup(dst)
    verified_runtime();configure_offline_hloc()
    from hloc.utils.io import get_matches
    pairs=root/'pairs.txt'
    with sqlite3.connect(root/'old.db') as db, pairs.open('x') as stream:
        db.execute('DELETE FROM two_view_geometries');db.execute('DELETE FROM matches')
        for pair in chosen:
            i,j=divmod(pair,2147483647);name0,name1=ids[i],ids[j]
            raw,_=get_matches(source/'matches.h5',name0,name1)
            raw=np.asarray(raw,dtype='<u4').reshape(-1,2)
            db.execute('INSERT INTO matches(pair_id,rows,cols,data) VALUES(?,?,2,?)',
                       (pair,len(raw),raw.tobytes() if len(raw) else None))
            stream.write(f'{name0} {name1}\n')
        db.commit()
        with sqlite3.connect(root/'database.db') as dst:db.backup(dst)
    times={}
    with lease(a.gpu) as waited:
        tick=time.monotonic()
        pycolmap.verify_matches(root/'old.db',pairs,options=verification_options())
        with sqlite3.connect(root/'old.db') as db:
            db.execute('UPDATE cameras SET params=?,prior_focal_length=1 WHERE camera_id=?',
                       (np.asarray(camera.params,dtype='<f8').tobytes(),camera.camera_id))
            db.execute('DELETE FROM two_view_geometries');db.commit()
        pycolmap.verify_matches(root/'old.db',pairs,options=verification_options(random_seed=42))
        times['old_two_pass']=time.monotonic()-tick
        tick=time.monotonic()
        new=verify_once(root/'database.db',pairs,camera,root,pycolmap)
        times['new_single_pass']=time.monotonic()-tick
        with sqlite3.connect(root/'old.db') as db:
            old_graph=accepted_graph_fingerprint(db.execute('SELECT pair_id,config,rows,cols,data FROM two_view_geometries'))
            old_tables=table_fingerprints(db)
        with sqlite3.connect(root/'database.db') as db:new_tables=table_fingerprints(db)
        same_graph=old_graph==new['accepted_match_graph_sha256']
        same_inputs={k:v for k,v in old_tables.items() if k!='two_view_geometries'}=={
            k:v for k,v in new_tables.items() if k!='two_view_geometries'}
        if not same_graph or not same_inputs:
            save(root/'failure.json',{'same_graph':same_graph,'same_inputs':same_inputs,'phase_seconds':times})
            raise RuntimeError('Single-pass optimization changed accepted tracks or raw feature/calibration identities')
        config=json.loads((a.original_job/'ooosplat-training-config.json').read_text())
        save(root/'main-gpu-config.json',main_gpu_configuration(config))
        sys.path.insert(0,str(a.runtime_repo/'scripts'))
        from ooosplat_060_runtime import ROOT,configuration
        runtime=configuration({});env=os.environ.copy()
        env.update(GPU=str(a.gpu),CUDA_VISIBLE_DEVICES=str(a.gpu),CUDA_DEVICE_ORDER='PCI_BUS_ID',
                   OOOSPLAT_PIPELINE_CONFIG=str(root/'main-gpu-config.json'),LD_LIBRARY_PATH=runtime['library_path'])
        env.pop('LD_PRELOAD',None)
        main_db=a.main_database.resolve(strict=True)
        if not main_db.is_relative_to(EXPERIMENTS):
            raise ValueError('Backend preflight must read an explicit retained private main-map DB')
        selection=json.loads(subprocess.check_output([str(ROOT/'ooosplat-ba-select'),'--colmap',runtime['binary'],
                                                       '--database',str(main_db)],env=env,text=True,timeout=180))
        save(root/'gpu-selection.json',selection)
        if selection['gpu_index'] is None:raise RuntimeError('Main-map GPU backend actual execution probe failed')
    if original_sha!=digest(original_db) or before!=production_identity():
        raise ValueError('Source or production identity changed during preflight')
    save(root/'complete.json',{'pairs':len(chosen),'same_accepted_graph':same_graph,'same_other_tables':same_inputs,
        'phase_seconds':times,'queue_seconds':waited,'gpu_selection':selection,'production_identity_unchanged':True,
        'source_database_sha256':original_sha,'source_database_unchanged':True,'full_reconstruction_test':False})


if __name__=='__main__':main()
