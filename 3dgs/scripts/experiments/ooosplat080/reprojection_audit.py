"""Read-only, recomputed COLMAP observation audit (not a quality gate).

Stored point.error may be stale/uninitialized. Report it separately from
projection errors recomputed with the actual camera, pose and observation.
Never edit/filter a reconstruction or infer global correctness from low error.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import numpy as np

from artifact_io import digest, save


def distribution(values):
    values = np.asarray(values, dtype=float).ravel()
    finite = values[np.isfinite(values)]
    return {
        'count': int(values.size), 'nonfinite': int(values.size-finite.size),
        'median': float(np.median(finite)) if finite.size else None,
        'p95': float(np.percentile(finite, 95)) if finite.size else None,
        'max': float(np.max(finite)) if finite.size else None,
        'gt_4': int(np.sum(finite > 4)), 'gt_10': int(np.sum(finite > 10)),
    }


def projected_observations(camera, matrix, points, pixels):
    points = np.asarray(points, dtype=float).reshape(-1, 3)
    pixels = np.asarray(pixels, dtype=float).reshape(-1, 2)
    matrix = np.asarray(matrix, dtype=float)
    if matrix.shape != (3, 4) or len(points) != len(pixels):
        raise ValueError('Expected aligned observations and a 3x4 camera-from-world pose')
    local = points @ matrix[:, :3].T + matrix[:, 3]
    # Use the actual official camera model, including radial distortion.
    projected = np.asarray(camera.img_from_cam(local, check_cheirality=False))
    residual = np.linalg.norm(projected-pixels, axis=1)
    return residual, local[:, 2]


def audit(model):
    rows, residuals, depths = [], [], []
    missing = 0
    for image in model.images.values():
        if not image.has_pose:
            continue
        xyz, xy = [], []
        for point in image.points2D:
            if not point.has_point3D():
                continue
            # PyCOLMAP's bound map supports membership/indexing, not dict.get.
            if point.point3D_id not in model.points3D:
                missing += 1
                continue
            landmark = model.points3D[point.point3D_id]
            xyz.append(landmark.xyz)
            xy.append(point.xy)
        if xyz:
            errors, z = projected_observations(model.cameras[image.camera_id],
                image.cam_from_world().matrix(), xyz, xy)
            residuals.append(errors)
            depths.append(z)
            rows.append({'name': image.name, 'image_id': image.image_id,
                         'actual_projection_px': distribution(errors),
                         'nonpositive_depth_observations': int(np.sum(z <= 0))})
    errors = np.concatenate(residuals) if residuals else np.empty(0)
    z = np.concatenate(depths) if depths else np.empty(0)
    stored = np.asarray([p.error for p in model.points3D.values()])
    return {
        'registered_images': model.num_reg_images(), 'points3D': len(model.points3D),
        'actual_projection_px': distribution(errors),
        'stored_point_error_px_not_recomputed': distribution(stored[stored >= 0]),
        'stored_point_error_unset': int(np.sum(stored < 0)),
        'missing_landmark_references': missing,
        'nonpositive_depth_observations': int(np.sum(z <= 0)),
        'nonfinite_depth_observations': int(np.sum(~np.isfinite(z))),
        'per_image': rows, 'quality_accepted': None,
        'low_reprojection_error_does_not_prove_correct_associations_or_poses': True,
    }


def main():
    import pycolmap
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', nargs=2, action='append', metavar=('LABEL', 'PATH'), required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or len({label for label, _ in args.model}) != len(args.model):
        raise ValueError('Use a NEW report path and unique labels')
    paths = {label: Path(path).resolve(strict=True) for label, path in args.model}
    hashes = {str(p): digest(p) for root in paths.values() for p in root.glob('*.bin')}
    if not hashes:
        raise ValueError('No binary models to audit')
    reports = {}
    started = time.monotonic()
    for label, path in paths.items():
        reports[label] = {'path': str(path), **audit(pycolmap.Reconstruction(path))}
    if hashes != {path: digest(Path(path)) for path in hashes}:
        raise ValueError('A source changed during read-only review')
    save(args.output, {'model_hashes': hashes, 'models_unchanged': True,
        'read_only': True, 'seconds': time.monotonic()-started, 'models': reports})
    print(json.dumps({label: {k: v for k, v in report.items() if k != 'per_image'}
                      for label, report in reports.items()}, allow_nan=False))


if __name__ == '__main__':
    main()
