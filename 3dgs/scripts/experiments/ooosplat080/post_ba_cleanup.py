"""Derived-map experiment using COLMAP's official post-BA point filters.

No camera/frame deletion or source writes; this is not a pose repair or an
automatic quality gate. The map is copied before any observations are removed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import numpy as np

from artifact_io import digest, save
from refinement_benchmark import EXPERIMENTS, production_identity
from reprojection_audit import audit


def official_filter(model, pycolmap):
    defaults = pycolmap.IncrementalPipelineOptions().mapper
    manager = pycolmap.ObservationManager(model)
    negative = manager.filter_observations_with_negative_depth()
    filtered = manager.filter_all_points3D(defaults.filter_max_reproj_error,
                                          defaults.filter_min_tri_angle)
    # Native counts can exclude cascade removals (e.g. deleting an entire
    # two-observation track). Before/after audits supply the actual totals.
    return {'native_negative_depth_filter_return_value': negative,
            'native_filter_all_points3D_return_value': filtered,
            'max_reprojection_error_px': defaults.filter_max_reproj_error,
            'min_triangulation_angle_degrees': defaults.filter_min_tri_angle,
            'thresholds_from_installed_official_mapper_defaults': True}


def camera_state(model):
    return ({im.name: im.cam_from_world().matrix().copy()
             for im in model.images.values() if im.has_pose},
            {i: camera.params.copy() for i, camera in model.cameras.items()})


def assert_camera_state(before, after):
    for a, b in zip(before, after):
        if set(a) != set(b) or any(not np.array_equal(a[k], b[k]) for k in a):
            raise ValueError('Point cleanup changed a camera, calibration, or frame identity')


def main():
    import pycolmap
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source, root = args.source.resolve(strict=True), args.output.resolve()
    if root.exists() or root.parent != EXPERIMENTS or source.parent != EXPERIMENTS:
        raise ValueError('Use a NEW private derived attempt')
    source_done = json.loads((source/'complete.json').read_text())
    if not source_done['production_identity_unchanged'] or (source/'failure.json').exists():
        raise ValueError('Source is not cleanly completed')
    evidence_path = source/'postflight-common-observations-v1.json'
    evidence = json.loads(evidence_path.read_text())
    paths = [*sorted((source/'sfm').glob('*.bin')),
             *[source/name for name in ('complete.json', 'input-identity.json', 'intent.json', 'report.json')],
             evidence_path]
    hashes = {str(p): digest(p) for p in paths}
    if not evidence['maps_unchanged'] or any(evidence['model_hashes'].get(str(p)) != hashes[str(p)]
            for p in (source/'sfm').glob('*.bin')):
        raise ValueError('Source model changed after its independent observation audit')
    before = production_identity()
    model = pycolmap.Reconstruction(source/'sfm')
    cameras = camera_state(model)
    tick = time.monotonic()
    raw = audit(model)
    statistics = official_filter(model, pycolmap)
    assert_camera_state(cameras, camera_state(model))
    clean = audit(model)
    if clean['nonpositive_depth_observations'] or clean['actual_projection_px']['nonfinite']:
        raise ValueError('Official point filter did not remove invalid observations')
    root.mkdir()
    (root/'sfm').mkdir()
    model.write(root/'sfm')
    assert_camera_state(cameras, camera_state(pycolmap.Reconstruction(root/'sfm')))
    inputs = json.loads((source/'input-identity.json').read_text())
    inputs['source_hashes'].update(hashes)
    save(root/'input-identity.json', inputs)
    intent = json.loads((source/'intent.json').read_text())
    save(root/'intent.json', {**intent, 'post_ba_cleanup_source': str(source),
         'source_code_sha256': {p.name: digest(p) for p in Path(__file__).parent.glob('*.py')},
         'post_ba_cleanup_only': True, 'time': time.time()})
    report = json.loads((source/'report.json').read_text())
    save(root/'report.json', {**report, 'points3D': len(model.points3D), 'summary': model.summary(),
         'phase_seconds': {'post_ba_cleanup_and_independent_reprojection_audit': time.monotonic()-tick},
         'cleanup': statistics, 'cameras_and_registered_views_unchanged': True,
         'visual_quality_accepted': None, 'full_training': False})
    save(root/'cleanup-audit.json', {'before': raw, 'after': clean, 'filter': statistics,
         'pose_repair_claimed': False, 'camera_state_exactly_preserved': True})
    if hashes != {p: digest(Path(p)) for p in hashes}:
        raise ValueError('An original source changed')
    after = production_identity()
    save(root/'complete.json', {'time': time.time(), 'derived_source': str(source),
         'elapsed_active_seconds': time.monotonic()-tick, 'cold_sfm_replayed': False,
         'production_before': before, 'production_after': after,
         'production_identity_unchanged': before == after, 'source_maps_unchanged': True})
    print(json.dumps({'source': str(source), 'points_before': raw['points3D'],
         'points_after': clean['points3D'], **statistics}, allow_nan=False))


if __name__ == '__main__':
    main()
