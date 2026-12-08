"""Private official COLMAP calibrated view-graph/global-SfM comparison.

Reuse only a COMPLETED HLOC detector/matcher database on original RGB. Make a
new SQLite snapshot; official view_graph_calibrator then global_mapper solve
new calibration, rotations, positions and tracks. Source optimized K/3D/poses
are not imported; the uncalibrated database's default camera rows are copied.
All loops/observations remain candidates; no hand pose smoothing/deletion.
This is not Nerfstudio's default or OOOSplat's default. Research weights stay
private; no platform, App, service restart or production result mutation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import sys
import time

from artifact_io import digest,save
from refinement_benchmark import EXPERIMENTS,child_environment,execute,lease,production_identity,validate_source_state

CODE=Path(__file__).resolve().parent


def table_fingerprints(db):
    result={}
    tables=[row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for table in tables:
        identifier='"'+table.replace('"','""')+'"'
        columns=list(db.execute('PRAGMA table_info('+identifier+')'))
        keys=[row[1] for row in sorted(columns,key=lambda row:row[5]) if row[5]]
        order=','.join('"'+key.replace('"','""')+'"' for key in keys) if keys else 'rowid'
        sha=hashlib.sha256()
        count=0
        for row in db.execute('SELECT * FROM '+identifier+' ORDER BY '+order):
            count+=1
            for value in row:
                blob=value if isinstance(value,bytes) else json.dumps(value,allow_nan=False).encode()
                sha.update(type(value).__name__.encode()+b':'+struct.pack('<Q',len(blob))+blob)
        result[table]={'rows':count,'sha256':sha.hexdigest()}
    return result


def snapshot_database(source,destination):
    if destination.exists():
        raise FileExistsError('Never overwrite a source/previous database')
    with sqlite3.connect(source.as_uri()+'?mode=ro',uri=True) as before,sqlite3.connect(destination) as after:
        before.execute('PRAGMA query_only=ON')
        expected=table_fingerprints(before)
        before.backup(after)
        if expected!=table_fingerprints(after):
            raise ValueError('SQLite snapshot lost input identities, pixels or verified matches')
    return expected


def global_arguments(database,images,output):
    return ['global_mapper','--database_path',str(database),'--image_path',str(images),'--output_path',str(output),
        '--default_random_seed','42','--GlobalMapper.num_threads','8','--GlobalMapper.random_seed','42',
        '--GlobalMapper.gp_gpu_index','0','--GlobalMapper.ba_gpu_index','0']


def camera_snapshot(path):
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        return [{'camera_id':i,'model_id':m,'width':w,'height':h,
                 'params':list(struct.unpack('<'+'d'*(len(p)//8),p)),'has_prior_focal_length':bool(prior)}
                for i,m,w,h,p,prior in db.execute('SELECT camera_id,model,width,height,params,prior_focal_length FROM cameras ORDER BY camera_id')]


def main():
    import numpy as np
    import pycolmap
    import subprocess
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('feature-source','source-unit','runtime-repo','output'):
        parser.add_argument('--'+name,required=True,type=str if name=='source-unit' else Path)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    args=parser.parse_args()
    feature_source,runtime,root=args.feature_source.resolve(strict=True),args.runtime_repo.resolve(strict=True),args.output.resolve()
    if root.exists() or root.parent!=EXPERIMENTS or not feature_source.is_relative_to(EXPERIMENTS):
        raise ValueError('Use a NEW private data1 geometry experiment')
    if os.environ.get('CUDA_VISIBLE_DEVICES')!=str(args.gpu) or os.environ.get('CUDA_DEVICE_ORDER')!='PCI_BUS_ID':
        raise ValueError('Expose only the explicitly leased physical GPU')
    state=subprocess.check_output(['systemctl','--user','show',args.source_unit,'-p','LoadState','-p','MainPID','-p','ActiveState','-p','Result'],text=True)
    validate_source_state(dict(row.split('=',1) for row in state.splitlines() if '=' in row))
    completed=json.loads((feature_source/'complete.json').read_text())
    if not completed['production_identity_unchanged'] or (feature_source/'failure.json').exists():
        raise ValueError('Feature source did not complete cleanly')
    inputs=json.loads((feature_source/'input-identity.json').read_text())
    source=Path(json.loads((feature_source/'intent.json').read_text())['source'])
    native=json.loads((source/'native-result.json').read_text())
    project=Path(native['projectPath']).resolve(strict=True)
    old_database=project/'work/colmap/database.db'
    source_db=feature_source/'sfm/database.db'
    source_hashes={**inputs['source_hashes'],**{str(p):digest(p) for p in [source_db,feature_source/'complete.json',feature_source/'features.h5',feature_source/'matches.h5']}}
    assert source_hashes=={p:digest(Path(p)) for p in source_hashes}
    root.mkdir()
    sparse,models=root/'sfm',root/'models'
    sparse.mkdir();models.mkdir()
    database=sparse/'database.db'
    snapshot=snapshot_database(source_db,database)
    cameras_before=camera_snapshot(database)
    save(root/'database-snapshot.json',{'source':str(source_db),'source_sha256':digest(source_db),
        'all_table_identities_equal':True,'tables':snapshot,'cameras_before':cameras_before})
    clean_inputs={k:v for k,v in inputs.items() if k!='old_features_matches_calibration_poses_points_imported'}
    save(root/'input-identity.json',{**clean_inputs,'source_hashes':source_hashes,
        'source_observation_database':str(old_database),'feature_cache_path':str(feature_source/'features.h5'),
        'match_cache_path':str(feature_source/'matches.h5'),'feature_and_match_rows_reused':True,
        'source_calibration_poses_or_landmarks_imported':False,
        'uncalibrated_default_camera_rows_copied':True})
    sys.path.insert(0,str(runtime/'scripts'))
    from ooosplat_060_runtime import configuration
    from ooosplat_engine import verify_colmap
    engines=verify_colmap(configuration({}))
    identity=production_identity()
    save(root/'intent.json',{'time':time.time(),'source':str(source),'feature_source':str(feature_source),
        'output':str(root),'source_unit':args.source_unit,'gpu':args.gpu,'source_hashes':source_hashes,
        'source_poses_points_or_calibration_reused':False,'feature_matching_reused':True,
        'official_colmap_runtime':engines,'official_source_commit':'bd1fcf6',
        'source_code_sha256':{p.name:digest(p) for p in CODE.glob('*.py')}})
    wrapper=root/'colmap'
    shutil.copy2(runtime/'scripts/ooosplat_080_engine.py',wrapper)
    wrapper.chmod(0o755)
    env=child_environment(runtime,root,args.gpu,'nerfstudio080')
    for variable,name in [('XDG_CACHE_HOME','cache'),('XDG_CONFIG_HOME','config'),('XDG_DATA_HOME','data')]:
        path=root/'xdg'/name
        path.mkdir(parents=True)
        env[variable]=str(path)
    timings={}
    started=time.monotonic()
    try:
        with lease(args.gpu) as waited:
            timings['official_view_graph_calibration']=execute(root,'view-graph-calibration',[
                '/usr/bin/python3',str(wrapper),'view_graph_calibrator','--database_path',str(database),
                '--default_random_seed','42'],env)
            save(root/'calibration.json',{'before':cameras_before,'after':camera_snapshot(database),
                'source_optimized_camera_parameters_imported':False,'uncalibrated_default_camera_rows_copied':True,
                'calibration_source':'official view_graph_calibrator, image pair geometry only'})
            timings['official_global_mapping']=execute(root,'global-mapping',[
                '/usr/bin/python3',str(wrapper),*global_arguments(database,project/'work/colmap_frames',models)],env,timeout=3600)
        candidates=[]
        for path in sorted(models.iterdir()):
            if not path.is_dir() or not (path/'cameras.bin').exists():
                continue
            model=pycolmap.Reconstruction(path)
            valid=model.num_reg_images()>=2 and len(model.points3D)>0 and all(np.isfinite(p.xyz).all() for p in model.points3D.values())
            valid=valid and all(np.isfinite(image.cam_from_world().matrix()).all() for image in model.images.values() if image.has_pose)
            valid=valid and all(np.isfinite(c.params).all() and c.width>0 and c.height>0 and c.params[0]>0 for c in model.cameras.values())
            candidates.append({'path':str(path),'registered':model.num_reg_images(),'points3D':len(model.points3D),'finite_usable':bool(valid)})
        eligible=[row for row in candidates if row['finite_usable']]
        if not eligible:
            raise RuntimeError('Official global mapper did not return a usable finite model')
        best=max(eligible,key=lambda row:row['registered'])
        for path in Path(best['path']).glob('*.bin'):
            shutil.copy2(path,sparse/path.name)
        with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
            fingerprints=table_fingerprints(db)
        unchanged={k:v for k,v in snapshot.items() if k not in {'cameras','two_view_geometries'}}
        if unchanged!={k:fingerprints[k] for k in unchanged}:
            raise ValueError('Official calibration/mapping unexpectedly changed features, matches or image identities')
        assert source_hashes=={p:digest(Path(p)) for p in source_hashes}
        model=pycolmap.Reconstruction(sparse)
        save(root/'report.json',{'input_images':len(inputs['ordered_images']),'registered_images':model.num_reg_images(),
            'registered_names':sorted(im.name for im in model.images.values() if im.has_pose),
            'points3D':len(model.points3D),'phase_seconds':timings,'candidates':candidates,'selected_model':best,
            'source_geometry_imported':False,'source_calibration_imported':False,'source_features_and_matches_reused':True,
            'source_rgb_and_database_unchanged':True,'cached_feature_rows_unchanged':True,
            'cameras':{str(i):{'model':str(c.model),'width':c.width,'height':c.height,'params':c.params.tolist()} for i,c in model.cameras.items()},
            'full_training':False,'visual_quality_accepted':None,'summary':model.summary()})
        after=production_identity()
        save(root/'complete.json',{'time':time.time(),'source':str(source),'feature_source':str(feature_source),
            'queue_seconds':waited,'elapsed_active_seconds':time.monotonic()-started-waited,
            'source_feature_matching_time_not_included':True,'production_before':identity,'production_after':after,
            'production_identity_unchanged':identity==after})
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    main()
