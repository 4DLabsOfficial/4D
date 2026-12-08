"""Read-only common-observation comparison of raw-image SfM models.

Native SIFT is independent of the new learned localization, NOT ground truth.
Use both models' actual radial cameras to unproject the SAME native pixels,
then compare in one fixed virtual pinhole analysis coordinate system.
No camera, frame, point, feature or match is changed or filtered for training.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import time

import numpy as np

from artifact_io import digest, save
from motion_audit import epipolar_errors, summarize
from pnp_audit import oriented_matches


def virtual_pixels(camera, raw, k):
    rays=np.asarray(camera.cam_from_img(raw))
    projected=np.c_[rays,np.ones(len(rays))]@np.asarray(k).T
    return projected[:,:2]/projected[:,2:]


def pose(image):
    result=np.eye(4)
    result[:3]=image.cam_from_world().matrix()
    return result


def pair_evidence(first,second,first_camera,second_camera,uv_first,uv_second,k):
    aa=virtual_pixels(first_camera,uv_first,k)
    bb=virtual_pixels(second_camera,uv_second,k)
    finite=np.isfinite(aa).all(axis=1)&np.isfinite(bb).all(axis=1)
    return summarize(epipolar_errors(aa[finite],bb[finite],k,k,pose(first),pose(second)))


def summary(rows,key):
    medians=[row[key]['median_px'] for row in rows if row[key]['count']>=20 and row[key]['median_px'] is not None]
    return {**summarize(medians),'review_pairs_gt_2_px':sum(x>2 for x in medians),
        'review_pairs_gt_10_px':sum(x>10 for x in medians),
        'counts_are_pairs_not_bad_cameras':True,'not_a_training_acceptance_gate':True}


def observation_database(inputs):
    hashes=inputs['source_hashes']
    explicit=inputs.get('source_observation_database')
    if explicit is not None and explicit not in hashes:
        raise ValueError('Explicit independent observation database is not hashed')
    database=[Path(explicit)] if explicit is not None else [Path(p) for p in hashes if Path(p).name=='database.db']
    if len(database)!=1:
        raise ValueError('Ambiguous source candidate database')
    return database[0]


def observation_context(inputs,source):
    """Bind legacy native-control metadata explicitly, not a fabricated result."""
    if 'source_preparation' in inputs:
        path=Path(inputs['source_preparation']).resolve(strict=True)
        if str(path) not in inputs['source_hashes']:
            raise ValueError('Fresh preparation checkpoint is not hashed')
        record=json.loads(path.read_text())
        checkpoint=record['checkpoint']
        project=Path(checkpoint['project']).resolve(strict=True)
        if (checkpoint['job']!=str(source) or checkpoint['stage']!='native-main-prepared-not-final-reconstruction'
                or record['native_full_job_completed'] is not False or not record['production_identity_unchanged']
                or not project.is_relative_to(source) or project!=Path(inputs['observation_project_path']).resolve(strict=True)):
            raise ValueError('Fresh preparation is not this exact isolated raw-video job')
        # Reference is explicitly the NEW partial main-map checkpoint, NOT a
        # fabricated completed control. Its actual count is checked on load.
        count=inputs['source_reference_registered_images']
        if not isinstance(count,int) or count<2:
            raise ValueError('Missing actual fresh main-map reference count')
        return project,count
    if 'source_completion' in inputs:
        receipt=Path(inputs['source_completion']).resolve(strict=True)
        if str(receipt) not in inputs['source_hashes']:
            raise ValueError('Original native completion is not part of source identity')
        record=json.loads(receipt.read_text())
        if Path(record['job']).resolve(strict=True)!=source:
            raise ValueError('Source completion belongs to a different original control')
        project=Path(record['summary']['main_first_receipts'][0]['image_path']).resolve(strict=True).parent.parent
        if project!=Path(inputs['observation_project_path']).resolve(strict=True):
            raise ValueError('Explicit source project differs from the real native completion')
        return project,record['summary']['registered_images']
    native=json.loads((source/'native-result.json').read_text())
    return Path(native['projectPath']).resolve(strict=True),native['registeredImages']


def terminal_state(fields,expected_invocation,seen):
    """A completed transient handle may clear InvocationID; active ones may not."""
    if fields.get('ActiveState') in {'active','activating'}:
        if fields.get('InvocationID')!=expected_invocation:
            raise ValueError('Source unit is a different invocation; never follow its replacement')
        return False,True
    if not seen:
        raise ValueError('The exact source invocation was not observed running by this watcher')
    if fields.get('MainPID')!='0' or fields.get('Result')!='success':
        raise RuntimeError('The watched geometry attempt did not finish successfully')
    return True,seen


def wait_for_source(unit,invocation,timeout=7200):
    seen=False
    start=time.monotonic()
    while time.monotonic()-start<timeout:
        raw=subprocess.check_output(['systemctl','--user','show',unit,'-p','MainPID',
            '-p','ActiveState','-p','InvocationID','-p','Result'],text=True)
        fields=dict(line.split('=',1) for line in raw.splitlines() if '=' in line)
        terminal,seen=terminal_state(fields,invocation,seen)
        if terminal:
            return
        time.sleep(10)
    raise TimeoutError('Read-only watcher timed out; no algorithm process stopped')


def main():
    import pycolmap
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--source-model',type=Path,required=True)
    parser.add_argument('--baseline-geometry',type=Path,help='Optional completed alternative map; still validate SIFT rows against source-model, never mix feature IDs')
    parser.add_argument('--new',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--wait-for-unit')
    parser.add_argument('--invocation')
    args=parser.parse_args()
    if args.output.exists():
        raise FileExistsError('Keep previous diagnostics')
    if bool(args.wait_for_unit)!=bool(args.invocation):
        raise ValueError('Waiting requires the exact original unit AND invocation')
    if args.wait_for_unit:
        wait_for_source(args.wait_for_unit,args.invocation)
    source,root=args.source.resolve(strict=True),args.new.resolve(strict=True)
    complete=json.loads((root/'complete.json').read_text())
    if not complete['production_identity_unchanged'] or (root/'failure.json').exists():
        raise ValueError('New geometry experiment did not complete cleanly')
    inputs=json.loads((root/'input-identity.json').read_text())
    hashes=inputs['source_hashes']
    assert hashes=={p:digest(Path(p)) for p in hashes}
    database=observation_database(inputs)
    observation_model=pycolmap.Reconstruction(args.source_model)
    baseline=args.source_model
    if args.baseline_geometry is not None:
        baseline_root=args.baseline_geometry.resolve(strict=True)
        record=json.loads((baseline_root/'complete.json').read_text())
        baseline_inputs=json.loads((baseline_root/'input-identity.json').read_text())
        if not record['production_identity_unchanged'] or baseline_inputs['original_rgb_sha256']!=inputs['original_rgb_sha256']:
            raise ValueError('Alternative baseline is not a completed map of the same exact raw RGB')
        baseline=baseline_root/'sfm'
    old=pycolmap.Reconstruction(baseline)
    new=pycolmap.Reconstruction(root/'sfm')
    project,source_registered=observation_context(inputs,source)
    if not args.source_model.resolve(strict=True).is_relative_to(project/'work/colmap') or len(observation_model.images)!=source_registered:
        raise ValueError('Wrong explicitly completed source model')
    model_hashes={str(p.resolve()):digest(p) for directory in [args.source_model,baseline,root/'sfm'] for p in directory.glob('*.bin')}
    order=inputs['ordered_images']
    maps=[{image.name:image for image in m.images.values() if image.has_pose} for m in (old,new)]
    observation_images={image.name:image for image in observation_model.images.values()}
    old_camera=next(iter(observation_model.cameras.values()))
    k=old_camera.calibration_matrix().copy()
    scale=640/max(old_camera.width,old_camera.height)
    k[0]*=scale
    k[1]*=scale
    with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        name_ids={name:i for i,name in db.execute('SELECT image_id,name FROM images')}
        features={}
        def points(name):
            if name not in features:
                count,cols,data=db.execute('SELECT rows,cols,data FROM keypoints WHERE image_id=?',(name_ids[name],)).fetchone()
                features[name]=np.frombuffer(data,dtype='<f4').reshape(count,cols)[:,:2].astype(float)
                if name in observation_images and not np.allclose(features[name],[p.xy for p in observation_images[name].points2D],atol=1e-3):
                    raise ValueError('Source SIFT/map feature row identity changed')
            return features[name]
        rows,candidate_only=[],[]
        for index,(a,b) in enumerate(zip(order,order[1:])):
            if a not in maps[1] or b not in maps[1]:
                continue
            matches=oriented_matches(db,name_ids[a],name_ids[b])
            if matches is None or len(matches)==0:
                continue
            aa,bb=points(a)[matches[:,0]],points(b)[matches[:,1]]
            row={'first':a,'second':b,'source_sequence_index':index,'matches':len(matches)}
            for label,model,mapping in [('before',old,maps[0]),('after',new,maps[1])]:
                if a not in mapping or b not in mapping:
                    row[label]=summarize(None)
                else:
                    ia,ib=mapping[a],mapping[b]
                    row[label]=pair_evidence(ia,ib,model.cameras[ia.camera_id],model.cameras[ib.camera_id],aa,bb,k)
            fresh=a not in maps[0] or b not in maps[0]
            row['candidate_only_pair']=fresh
            (candidate_only if fresh else rows).append(row)
    assert hashes=={p:digest(Path(p)) for p in hashes}
    assert model_hashes=={p:digest(Path(p)) for p in model_hashes}
    save(args.output,{'source_model':str(baseline.resolve()),'new_model':str(root/'sfm'),
        'source_observation_model':str(args.source_model.resolve()),'alternative_baseline_used':args.baseline_geometry is not None,
        'model_hashes':model_hashes,'source_images_and_database_unchanged':True,'maps_unchanged':True,
        'source_registered':len(maps[0]),'new_registered':len(maps[1]),'input_images':len(order),
        'source_registered_missing_new':sorted(set(maps[0])-set(maps[1])),
        'newly_registered':sorted(set(maps[1])-set(maps[0])),
        'common_adjacent_pairs':len(rows),'common_virtual_analysis_K':k.tolist(),
        'raw_radial_pixels_unprojected_with_each_actual_camera':True,
        'before_summary':summary(rows,'before'),'after_summary':summary(rows,'after'),
        'sift_is_independent_of_new_learned_map_but_not_ground_truth':inputs.get('candidate_mapping_feature_family')!='native_sift',
        'candidate_only_adjacent_pairs':len(candidate_only),'candidate_only_summary':summary(candidate_only,'after'),
        'pose_ground_truth':False,'training_quality_accepted':None,'pairs':rows,'candidate_only_pairs':candidate_only})


if __name__=='__main__':
    main()
