"""Private, fixed-pose HLOC auxiliary-map experiment; NEVER a production gate.

Nerfstudio supports HLOC feature/matcher alternatives. This experiment uses
upstream known-pose triangulation and absolute localization, not a new SfM
implementation. Probe queries are excluded from auxiliary landmark creation.
All original RGB, cameras, database and completed results remain read-only.
SuperPoint weights are research-only; this is not a commercial deployment.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import sqlite3
import time

import numpy as np

from artifact_io import digest, save
from learned_observation_audit import configure_offline_hloc, verified_runtime, RUNTIME_SHA
from motion_audit import epipolar_errors, summarize
from refinement_benchmark import EXPERIMENTS, lease, production_identity
from source_model import recorded_database


def candidate_pairs(order, available, verified):
    """Retain ALL existing verified proposals, including distant loop pairs.

    Quadratic video neighbors supplement them, in the original 1200-frame
    order, not a compressed sequence that conceals unregistered gaps.
    """
    if len(order) != len(set(order)) or not available <= set(order):
        raise ValueError('Feature-map images must have unique complete source identities')
    pairs = set()
    for a, b in verified:
        if a != b and a in available and b in available:
            pairs.add(tuple(sorted((a, b))))
    for i, a in enumerate(order):
        for offset in (1, 2, 4, 8):
            if i+offset < len(order):
                b = order[i+offset]
                if a in available and b in available:
                    pairs.add(tuple(sorted((a, b))))
    return sorted(pairs)


def split_pairs(pairs, query_names):
    references, queries = [], []
    for a, b in pairs:
        if a in query_names and b in query_names:
            continue
        (queries if a in query_names or b in query_names else references).append((a, b))
    return references, queries


def fixed_model_audit(before, after):
    if set(before.images) != set(after.images) or set(before.cameras) != set(after.cameras):
        raise ValueError('Fixed-camera identities changed')
    maximum = 0.
    for i, image in before.images.items():
        other = after.images[i]
        a, b = image.cam_from_world().matrix(), other.cam_from_world().matrix()
        if not np.isfinite(a).all() or not np.isfinite(b).all():
            raise ValueError('Nonfinite fixed pose')
        error = float(np.max(abs(a-b)))
        if image.name != other.name or image.camera_id != other.camera_id or error > 1e-9:
            raise ValueError('Auxiliary triangulation moved a reference pose')
        maximum = max(maximum, error)
    for i, camera in before.cameras.items():
        other = after.cameras[i]
        if (camera.width, camera.height, str(camera.model)) != (other.width, other.height, str(other.model)):
            raise ValueError('Fixed camera model or dimensions changed')
        if not np.array_equal(camera.params, other.params) or not np.isfinite(camera.params).all():
            raise ValueError('Fixed camera intrinsics changed')
    return {'reference_camera_count':len(before.images), 'intrinsics_unchanged':True,
            'max_pose_matrix_error':maximum, 'coordinate_system_unchanged':True}


def pose_matrix(image):
    result = np.eye(4)
    result[:3] = image.cam_from_world().matrix()
    return result


def reprojection_errors(uv, xyz, camera, pose):
    camera_xyz = np.asarray(xyz) @ pose[:3,:3].T + pose[:3,3]
    projected = camera.img_from_cam(camera_xyz)
    errors = np.linalg.norm(projected-np.asarray(uv), axis=1)
    errors[(camera_xyz[:,2]<=0) | ~np.isfinite(errors)] = np.inf
    return errors


def distinct_support(uv_ids, point_ids, inliers):
    """No repeated hypotheses for the same 2D feature/landmark inflate support."""
    used_uv, used_xyz, rows = set(), set(), []
    for index in np.flatnonzero(inliers):
        uv, xyz = int(uv_ids[index]), int(point_ids[index])
        if uv not in used_uv and xyz not in used_xyz:
            rows.append(int(index))
            used_uv.add(uv)
            used_xyz.add(xyz)
    return rows


def upstream_triangulation(triangulation, destination, reference, images, pairs, features, matches):
    # Upstream creates/deletes database.db: never let it see an existing target.
    if destination.exists():
        raise FileExistsError('Never overwrite an auxiliary map/database')
    return triangulation.main(destination, reference, images, pairs, features, matches,
        skip_geometric_verification=False, estimate_two_view_geometries=True,
        mapper_options={'fix_existing_frames':True, 'num_threads':8, 'random_seed':42,
            'ba_refine_focal_length':False, 'ba_refine_principal_point':False,
            'ba_refine_extra_params':False, 'ba_refine_sensor_from_rig':False}, verbose=True)


def worker(source, audit, root):
    import pycolmap
    from hloc import extract_features, match_features, triangulation
    from hloc.localize_sfm import QueryLocalizer, pose_from_cluster, do_covisibility_clustering
    from hloc.utils.io import get_keypoints
    completed = json.loads((source/'complete.json').read_text())
    assert completed['same_rgb_as_control'] and completed['same_training_budget_as_control']
    source_intent = json.loads((source/'intent.json').read_text())
    database = recorded_database(source_intent)
    model_path, images = source/'job/dataset/sparse/0', source/'job/dataset/images'
    model = pycolmap.Reconstruction(model_path)
    if len(model.cameras)!=1 or str(next(iter(model.cameras.values())).model).split('.')[-1]!='PINHOLE':
        raise ValueError('This diagnostic requires the actual paired shared PINHOLE RGB dataset')
    by_name = {image.name:image for image in model.images.values()}
    manifest = json.loads((audit/'neural-manifest.json').read_text())
    assert manifest['all_targets_fixed_before_learned_feature_inference']
    query_names = {pair['first']['name'] for pair in manifest['pairs']}
    if not query_names or not query_names < set(by_name):
        raise ValueError('Explicit probe queries must be a proper source subset')
    original_source = Path(completed['source'])
    order = json.loads((original_source/'motion-audit-source-order.json').read_text())
    paths = [*model_path.glob('*.bin'), database, source/'complete.json', source/'intent.json', audit/'neural-manifest.json',
             original_source/'motion-audit-source-order.json']
    paths += [images/name for name in by_name]
    hashes = {str(p):digest(p) for p in paths}
    for pair in manifest['pairs']:
        for key in ('after_first', 'after_second'):
            view = pair[key]
            if not np.allclose(pose_matrix(by_name[view['name']]), view['w2c'], atol=1e-8):
                raise ValueError('Probe observation does not refer to this completed camera map')
    with sqlite3.connect(database.as_uri()+'?mode=ro', uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        names = dict(db.execute('SELECT image_id,name FROM images'))
        verified = [(names[p//2147483647], names[p%2147483647]) for p, in db.execute(
            'SELECT pair_id FROM two_view_geometries WHERE rows > 0')]
    pairs = candidate_pairs(order, set(by_name), verified)
    ref_pairs, query_pairs = split_pairs(pairs, query_names)
    save(root/'source-identity.json',{'source_hashes':hashes, 'query_names':sorted(query_names),
        'reference_images':len(by_name)-len(query_names), 'original_images_removed':False,
        'queries_excluded_from_auxiliary_landmark_creation':True, 'all_existing_verified_proposals_retained':True,
        'all_pairs':len(pairs), 'reference_pairs':len(ref_pairs), 'query_pairs':len(query_pairs)})
    reference = pycolmap.Reconstruction()
    for camera in model.cameras.values():
        reference.add_camera(copy.deepcopy(camera))
    for rig in model.rigs.values():
        reference.add_rig(copy.deepcopy(rig))
    for name in order:
        if name in by_name and name not in query_names:
            image = by_name[name]
            # A pose-only reference avoids all original SIFT rows/landmark IDs.
            clean = pycolmap.Image(name=name, camera_id=image.camera_id, image_id=image.image_id)
            reference.add_image_with_trivial_frame(clean, image.cam_from_world())
    ref_path = root/'pose-only-reference'
    ref_path.mkdir()
    reference.write(ref_path)
    times = {}
    def execute(phase, function):
        pending = root/'status.next.json'
        pending.write_text(json.dumps({'phase':phase, 'time':time.time()}))
        pending.replace(root/'status.json')
        started = time.monotonic()
        result = function()
        times[phase] = time.monotonic()-started
        return result
    features, matches = root/'features.h5', root/'matches.h5'
    full_pairs, ref_pair_path = root/'pairs-all.txt', root/'pairs-reference.txt'
    for path, values in [(full_pairs,ref_pairs+query_pairs), (ref_pair_path,ref_pairs)]:
        with path.open('x') as stream:
            stream.write(''.join(f'{a} {b}\n' for a,b in values))
    execute('official-superpoint', lambda:extract_features.main(
        copy.deepcopy(extract_features.confs['superpoint_inloc']), images,
        image_list=[n for n in order if n in by_name], feature_path=features, as_half=False))
    execute('official-lightglue', lambda:match_features.main(
        copy.deepcopy(match_features.confs['superpoint+lightglue']), full_pairs, features, matches=matches))
    auxiliary = execute('official-known-pose-triangulation',lambda:upstream_triangulation(
        triangulation, root/'auxiliary-model',ref_path, images,ref_pair_path,features,matches))
    identity = fixed_model_audit(reference, auxiliary)
    for image in auxiliary.images.values():
        expected = get_keypoints(features, image.name)+.5
        actual = np.array([p.xy for p in image.points2D]).reshape(-1,2)
        if expected.shape != actual.shape or not np.allclose(expected,actual,atol=1e-6):
            raise ValueError('Official SuperPoint feature rows lost their auxiliary 3D association')
    if any(auxiliary.images[e.image_id].name in query_names
           for point in auxiliary.points3D.values() for e in point.track.elements):
        raise ValueError('A held-out query leaked into auxiliary landmarks')
    save(root/'fixed-map-audit.json',{**identity,'points3D':len(auxiliary.points3D),
        'all_feature_rows_verified':True, 'no_query_observations_in_auxiliary_map':True})
    localizer = QueryLocalizer(auxiliary, {'estimation':{'ransac':{'max_error':12.,'random_seed':42}},
        'refinement':{'refine_focal_length':False,'refine_extra_params':False}})
    neighbors = {name:set() for name in query_names}
    for a,b in query_pairs:
        q,r = (a,b) if a in query_names else (b,a)
        neighbors[q].add(by_name[r].image_id)
    rows = []
    def localize():
        for name in order:
            if name not in query_names:
                continue
            query = by_name[name]
            original = pose_matrix(query)
            refs = sorted(neighbors[name])
            clusters = do_covisibility_clustering(refs, auxiliary) if refs else []
            groups = [refs]+[c for c in clusters if c!=refs] if refs else []
            attempts, best = [], None
            for group in groups:
                camera = copy.deepcopy(model.cameras[query.camera_id])
                ret, log = pose_from_cluster(localizer,name,camera,group,features,matches)
                if ret is None:
                    attempts.append({'references':group,'status':'no_pose'})
                    continue
                proposed = np.eye(4)
                proposed[:3] = ret['cam_from_world'].matrix()
                ids = np.array(log['points3D_ids'])
                uv_ids = np.array(log['keypoint_index_to_db'][0])
                uv = log['keypoints_query']
                xyz = np.array([auxiliary.points3D[int(i)].xyz for i in ids])
                before = reprojection_errors(uv,xyz,camera,original)
                after = reprojection_errors(uv,xyz,camera,proposed)
                support = distinct_support(uv_ids, ids, np.asarray(ret['inlier_mask']) & (after<=12))
                before_support = distinct_support(uv_ids,ids,before<=12)
                count = len(set(uv_ids.tolist()))
                accepted = len(support)>=30 and len(support)/max(count,1)>=.25
                attempt = {'references':group,'distinct_proposed_support':len(support),
                    'distinct_original_support_same_pool':len(before_support),'distinct_query_features':count,
                    'passes_original_native_absolute_pose_limits':accepted,'proposed_pose':proposed.tolist(),
                    'original_on_proposed_inliers':summarize(before[support]),
                    'proposed_on_proposed_inliers':summarize(after[support])}
                attempts.append(attempt)
                if accepted and (best is None or len(support)>best['distinct_proposed_support']):
                    best = attempt
            row = {'name':name,'original_pose':original.tolist(),'best':best,'attempts':attempts,
                'original_camera_updated':False,'query_landmarks_used_to_build_map':False}
            save(root/f'query-{query.image_id:05d}.json',row)
            rows.append(row)
    execute('official-held-out-query-localization',localize)
    proposals = {row['name']:np.array(row['best']['proposed_pose']) for row in rows if row['best'] is not None}
    diagnostics = []
    for pair in manifest['pairs']:
        aa,bb = pair['after_first'], pair['after_second']
        a,b = aa['name'],bb['name']
        first = np.array(pair.get('native_visual_points_first',[])).reshape(-1,2)
        second = np.array(pair.get('native_visual_points_second',[])).reshape(-1,2)
        ks = []
        for view in (aa,bb):
            k = np.array(view['K'],dtype=float)
            scale = min(1.,640/max(view['width'],view['height']))
            k[0] *= round(view['width']*scale)/view['width']
            k[1] *= round(view['height']*scale)/view['height']
            ks.append(k)
        before = [pose_matrix(by_name[n]) for n in (a,b)]
        after = [proposals.get(n,pose_matrix(by_name[n])) for n in (a,b)]
        diagnostics.append({'first':a,'second':b,'timestamp':aa['timestamp'],
            'native_sift_sample_not_used_in_learned_localization':True,
            'both_original':summarize(epipolar_errors(first,second,*ks,*before)),
            'first_query_only':summarize(epipolar_errors(first,second,*ks,after[0],before[1])),
            'both_proposals':summarize(epipolar_errors(first,second,*ks,*after))})
    assert hashes == {path:digest(Path(path)) for path in hashes}
    save(root/'report.json',{'source_model_unchanged':True,'source_rgb_and_database_unchanged':True,
        'queries_excluded_from_auxiliary_landmarks':True,'production_camera_updates':False,
        'source_model':str(model_path),'source_image_count':len(model.images),'query_count':len(query_names),
        'successful_query_hypotheses':len(proposals),'auxiliary_map':identity,'phase_seconds':times,
        'query_results':rows,'independent_native_sift_diagnostics':diagnostics,
        'not_ground_truth_or_training_quality_acceptance':True})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source','audit','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],default=2)
    args = parser.parse_args()
    source,audit,root = args.source.resolve(strict=True), args.audit.resolve(strict=True), args.output.resolve()
    if root.parent != EXPERIMENTS or root.exists() or not source.is_relative_to(EXPERIMENTS) or not audit.is_relative_to(EXPERIMENTS):
        raise ValueError('Use a NEW private data1 map experiment')
    if os.environ.get('CUDA_VISIBLE_DEVICES')!=str(args.gpu) or os.environ.get('CUDA_DEVICE_ORDER')!='PCI_BUS_ID':
        raise ValueError('Expose only the leased physical GPU')
    verified_runtime()
    root.mkdir()
    before = production_identity()
    save(root/'intent.json',{'source':str(source),'audit':str(audit),'gpu':args.gpu,'time':time.time(),
        'runtime_sha256':RUNTIME_SHA,'full_training':False,'research_only_weights':True,
        'source_code_sha256':{p.name:digest(p) for p in Path(__file__).parent.glob('*.py')}})
    started = time.monotonic()
    try:
        with lease(args.gpu) as waited:
            (root/'cache').mkdir()
            os.environ['XDG_CACHE_HOME']=str(root/'cache')
            torch = configure_offline_hloc()
            worker(source,audit,root)
            peak = torch.cuda.max_memory_allocated()
        verified_runtime()
        after = production_identity()
        save(root/'complete.json',{'time':time.time(),'production_before':before,'production_after':after,
            'production_identity_unchanged':before==after,'queue_seconds':waited,
            'elapsed_active_seconds':time.monotonic()-started-waited,'peak_gpu_allocated_bytes':peak})
        print(json.dumps({'auxiliary_feature_map_complete':True,'root':str(root)}),flush=True)
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    main()
