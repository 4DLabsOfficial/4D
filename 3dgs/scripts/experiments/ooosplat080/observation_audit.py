"""Read-only triangulated-map evidence from native SIFT and independent KLT.

Use correct, paired-undistorted corner-origin pixels for BOTH feature families.
Do not treat the flow diagnostic itself as truth or gate a production job.
The output is a NEW audit plus an explicit pair/image manifest for a third,
independent learned-feature probe. No source model, database or RGB is written.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import time

import numpy as np

from artifact_io import digest, save
from motion_audit import PIXEL_CONVENTION, adjacent_pairs, epipolar_errors, fit_plane, summarize
from pnp_audit import oriented_matches
from source_model import recorded_database, recorded_model
from temporal_pose_selection import raw_control_views, track_pair


def corner_points_from_raw(camera, raw_xy, target_k, scales):
    """Native SIFT is ALREADY corner-origin; never add another half pixel."""
    rays = camera.cam_from_img(np.asarray(raw_xy, dtype=float))
    projected = np.c_[rays, np.ones(len(rays))] @ np.asarray(target_k).T
    return (projected[:, :2] / projected[:, 2:]) * np.asarray(scales)


def target_pairs(previous_rows, available, order):
    """All previous >10px review pairs plus fixed broad controls, not successes."""
    reasons = {}
    def add(a, b, why):
        if a in available and b in available:
            reasons.setdefault((a, b), set()).add(why)
    for row in previous_rows:
        if max(row.get('before') or 0, row.get('after_ba') or 0) > 10:
            add(row['first'], row['second'], 'all_previous_large_residuals')
    for index in range(0, len(order)-1, 150):
        add(order[index], order[index+1], 'fixed_whole_video_controls')
    # These known poor-render views were selected BEFORE the learned probe;
    # do not use neural results or only old KLT errors to choose its examples.
    for index in (170, 172, 225, 226):
        if index + 1 < len(order):
            add(order[index], order[index+1], 'predeclared_near_surface_visual_reviews')
    return reasons


def main():
    import cv2
    import pycolmap
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('refinement', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    root = args.refinement.resolve(strict=True)
    if args.output.exists():
        raise FileExistsError('Keep previous diagnostics; never overwrite an audit')
    completed = json.loads((root/'complete.json').read_text())
    source = Path(completed['source']).resolve(strict=True)
    intent = json.loads((root/'intent.json').read_text())
    hashes = intent['source_hashes']
    assert hashes == {path:digest(Path(path)) for path in hashes}
    raw = pycolmap.Reconstruction(recorded_model(intent))
    database = recorded_database(intent)
    identity = json.loads((root/'source-model-identity.json').read_text())
    assert identity['all_camera_and_point_identities_verified'] and identity['all_points_checked']
    before = {v['name']:v for v in raw_control_views(source, identity)}
    after = {v['name']:v for v in json.loads((root/'cameras-ba.json').read_text())['views']}
    order = json.loads((source/'motion-audit-source-order.json').read_text())
    previous = json.loads((root/'postflight/heldout-motion.json').read_text())
    targets = target_pairs(previous['pairs'], before, order)
    by_name = {image.name:image for image in raw.images.values()}
    assert set(before) == set(after) == set(by_name)
    cv2.setNumThreads(4)
    cv2.setRNGSeed(42)
    args.output.mkdir()
    started = time.monotonic()
    source_complete_hash = digest(root/'complete.json')
    source_model_hashes = {str(p):digest(p) for p in (root/'final-sparse').glob('*.bin')}
    rows, neural = [], []
    cache = {}
    with sqlite3.connect(database.as_uri()+'?mode=ro', uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        def native_features(name):
            if name not in cache:
                image = by_name[name]
                assert db.execute('SELECT name FROM images WHERE image_id=?',(image.image_id,)).fetchone() == (name,)
                n, columns, blob = db.execute('SELECT rows,cols,data FROM keypoints WHERE image_id=?',(image.image_id,)).fetchone()
                xy = np.frombuffer(blob, dtype='<f4').reshape(n, columns)[:, :2].astype(float)
                assert n == len(image.points2D) and np.allclose(xy, [point.xy for point in image.points2D], atol=1e-3)
                view = before[name]
                factor = min(1., 640/max(view['width'], view['height']))
                scales = [round(view['width']*factor)/view['width'], round(view['height']*factor)/view['height']]
                cache[name] = corner_points_from_raw(raw.cameras[image.camera_id], xy, view['K'], scales)
            return cache[name]

        for aa,bb in adjacent_pairs(order, list(before.values())):
            a,b = aa['name'],bb['name']
            row = {'first':a,'second':b,'timestamp':aa['timestamp']}
            tracks = track_pair(aa,bb)
            if tracks is None:
                row['status'] = 'unknown_flow'
                ks=[]
                for view in (aa,bb):
                    k=np.array(view['K'],dtype=float)
                    factor=min(1.,640/max(view['width'],view['height']))
                    k[0]*=round(view['width']*factor)/view['width']
                    k[1]*=round(view['height']*factor)/view['height']
                    ks.append(k)
                for label in ['before','after']:
                    row[f'flow_{label}']=summarize(None)
                    row[f'flow_plane_subset_{label}']=summarize(None)
                row['plane_inlier_fraction']=None
            else:
                first,second,ks,_ = tracks
                # Nonplanar scenes need not fit a homography; its mask is only
                # diagnostic and is never imported into SfM.
                _, mask = fit_plane(first,second)
                for label,views in [('before',before),('after',after)]:
                    residual = epipolar_errors(first,second,*ks,np.array(views[a]['w2c']),np.array(views[b]['w2c']))
                    row[f'flow_{label}'] = summarize(residual)
                    row[f'flow_plane_subset_{label}'] = summarize(residual[mask.ravel()==1] if residual is not None and mask is not None else None)
                row['status'] = 'observed' if len(first) else 'unknown_flow'
                row['plane_inlier_fraction'] = float(mask.mean()) if mask is not None else None
            matches = oriented_matches(db,by_name[a].image_id,by_name[b].image_id)
            pa,pb = native_features(a)[matches[:,0]],native_features(b)[matches[:,1]]
            finite = np.isfinite(pa).all(axis=1)&np.isfinite(pb).all(axis=1)
            row['native_matches'] = len(matches)
            row['nonprojectable_native_matches'] = int((~finite).sum())
            pa,pb = pa[finite],pb[finite]
            # Compare feature families on the SAME paired image footprint;
            # raw SIFT features outside the undistortion crop are not visible
            # to either KLT or a learned detector on the paired RGB.
            valid = np.ones(len(pa),dtype=bool)
            for points,view in [(pa,aa),(pb,bb)]:
                factor=min(1.,640/max(view['width'],view['height']))
                width,height=round(view['width']*factor),round(view['height']*factor)
                valid &= ((points[:,0]>=0)&(points[:,0]<width)&(points[:,1]>=0)&(points[:,1]<height))
            row['native_matches_outside_paired_crop']=int((~valid).sum())
            pa,pb=pa[valid],pb[valid]
            for label,views in [('before',before),('after',after)]:
                if len(pa):
                    result = epipolar_errors(pa,pb,*ks,np.array(views[a]['w2c']),np.array(views[b]['w2c']))
                    row[f'native_{label}'] = summarize(result)
                else:
                    row[f'native_{label}'] = summarize(None)
            rows.append(row)
            if any(row[f'{family}_after']['count']>=20 and row[f'{family}_after']['median_px']>10
                   for family in ['flow','native'] if row[f'{family}_after']['median_px'] is not None):
                targets.setdefault((a,b),set()).add('all_corrected_large_feature_residuals')
            if (a,b) in targets:
                indices=np.linspace(0,len(pa)-1,min(80,len(pa))).astype(int)
                neural.append({'first':aa,'second':bb,'after_first':after[a],'after_second':after[b],
                    'analysis_K_first':ks[0].tolist(),'analysis_K_second':ks[1].tolist(),
                    'native_visual_points_first':pa[indices].tolist(),
                    'native_visual_points_second':pb[indices].tolist(),
                    'selection_reasons':sorted(targets[a,b]),'observations':row})
        # Ensure a textureless/failed optical-flow example remains in the probe.
        # Learned matching is independent and may still succeed there.
        present = {(pair['first']['name'],pair['second']['name']) for pair in neural}
        for (a,b),why in targets.items():
            if (a,b) not in present:
                neural.append({'first':before[a],'second':before[b],'after_first':after[a],'after_second':after[b],
                    'selection_reasons':sorted(why),'observations':next(r for r in rows if r['first']==a and r['second']==b)})
    image_hashes = {v['path']:digest(Path(v['path'])) for pair in neural for v in [pair['first'],pair['second']]}
    assert hashes == {path:digest(Path(path)) for path in hashes}
    assert digest(root/'complete.json') == source_complete_hash
    assert source_model_hashes == {path:digest(Path(path)) for path in source_model_hashes}
    save(args.output/'observations.json',{'refinement':str(root),'source':str(source),'pixel_convention':PIXEL_CONVENTION,
        'maps_modified':False,'feature_matches_added':False,'training_started':False,
        'all_flow_tracks_not_previous_heldout_partition':True,'pose_ground_truth':False,
        'elapsed_seconds':time.monotonic()-started,'pairs':rows})
    save(args.output/'neural-manifest.json',{'refinement':str(root),'source':str(source),'pairs':neural,
        'image_sha256':image_hashes,'pixel_convention':PIXEL_CONVENTION,'source_model_hashes':source_model_hashes,
        'all_targets_fixed_before_learned_feature_inference':True})
    print(json.dumps({'audit_complete':True,'observed_pairs':len(rows),'neural_probe_pairs':len(neural),
                      'seconds':time.monotonic()-started}),flush=True)


if __name__ == '__main__':
    main()
