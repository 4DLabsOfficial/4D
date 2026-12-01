"""Resolve a recorded SfM identity, never guess a sparse submodel directory."""
from __future__ import annotations

from pathlib import Path

import numpy as np

REQUIRED_MODEL_FILES = {"cameras.bin", "images.bin", "points3D.bin"}


def recorded_model(intent):
    known = {Path(path).resolve() for path in intent["source_hashes"]}
    if "source_model" in intent:
        result = Path(intent["source_model"]).resolve()
        if not {result / name for name in REQUIRED_MODEL_FILES} <= known:
            raise ValueError("Explicit source model is not in the immutable source receipt")
        return result
    # Compatibility with the earlier completed task300 receipt. Infer only an
    # unambiguous fully hashed model; never interpret directory0/1 as the map.
    parents = {path.parent for path in known if path.name in REQUIRED_MODEL_FILES}
    candidates = [parent for parent in parents if {parent / name for name in REQUIRED_MODEL_FILES} <= known]
    if len(candidates) != 1:
        raise ValueError("Ambiguous legacy source receipt; an explicit source model is required")
    return candidates[0]


def recorded_database(intent):
    known = {Path(path).resolve() for path in intent["source_hashes"]}
    if "source_database" in intent:
        result = Path(intent["source_database"]).resolve()
        if result not in known:
            raise ValueError("Explicit source database is not in the immutable source receipt")
        return result
    candidates = [path for path in known if path.name == "database.db"]
    if len(candidates) != 1:
        raise ValueError("Ambiguous legacy database identity")
    return candidates[0]


def geometry_identity(raw_poses, target_poses, raw_points, target_points):
    """Verify WHOLE same-map geometry up to a global coordinate similarity.

    Calibrated image pixels may differ through native undistortion, but image
    and point identities and their entire geometry must agree. Counts alone
    cannot distinguish two different maps of the same size.
    """
    from compare_camera_trajectories import fit_similarity
    if set(raw_poses) != set(target_poses) or set(raw_points) != set(target_points):
        raise ValueError("Source and native training model identities differ")
    names, ids = sorted(raw_poses), sorted(raw_points)
    raw = np.array([raw_poses[name] for name in names], dtype=np.float64)
    target = np.array([target_poses[name] for name in names], dtype=np.float64)
    xyz = np.array([raw_points[i] for i in ids], dtype=np.float64)
    target_xyz = np.array([target_points[i] for i in ids], dtype=np.float64)
    if not len(ids) or not all(np.isfinite(array).all() for array in (raw, target, xyz, target_xyz)):
        raise ValueError("Empty or nonfinite source geometry")
    first = -np.einsum("nji,nj->ni", raw[:, :3, :3], raw[:, :3, 3])
    second = -np.einsum("nji,nj->ni", target[:, :3, :3], target[:, :3, 3])
    scale, rotation, translation = fit_similarity(first, second)
    center_error = np.linalg.norm(scale * first @ rotation.T + translation - second, axis=1)
    point_error = np.linalg.norm(scale * xyz @ rotation.T + translation - target_xyz, axis=1)
    rotation_error = float(np.max(abs(target[:, :3, :3] - raw[:, :3, :3] @ rotation.T)))
    extent = max(float(np.linalg.norm(np.ptp(second, axis=0))), 1.0)
    tolerance = 1e-6 * extent
    if scale <= 0 or center_error.max() > tolerance or point_error.max() > tolerance or rotation_error > 1e-6:
        raise ValueError("Candidate is not the actual native training map up to a single gauge transform")
    return {"all_camera_and_point_identities_verified": True, "camera_count": len(names), "point_count": len(ids),
        "all_points_checked": True, "scale": scale, "rotation": rotation.tolist(), "translation": translation.tolist(),
        "max_center_error": float(center_error.max()), "max_point_error": float(point_error.max()),
        "max_rotation_matrix_error": rotation_error, "coordinate_tolerance": tolerance}


def validate_models(raw, target):
    def poses(model):
        values = {}
        for image in model.images.values():
            value = np.eye(4)
            value[:3] = image.cam_from_world().matrix()
            values[image.name] = value
        return values
    return geometry_identity(poses(raw), poses(target), {i: p.xyz for i, p in raw.points3D.items()},
                             {i: p.xyz for i, p in target.points3D.items()})


def main():
    """Generate a separate read-only identity receipt; never rewrite old jobs."""
    import argparse
    from artifact_io import digest, save
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('raw', type=Path)
    parser.add_argument('native', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError('Preserve previous identity receipts')
    import pycolmap
    paths = [*args.raw.glob('*.bin'), *args.native.glob('*.bin')]
    hashes = {str(path.resolve()): digest(path) for path in paths}
    report = validate_models(pycolmap.Reconstruction(args.raw), pycolmap.Reconstruction(args.native))
    assert hashes == {path: digest(Path(path)) for path in hashes}
    report.update(raw_model=str(args.raw.resolve()), native_model=str(args.native.resolve()), source_hashes=hashes)
    save(args.output, report)


if __name__ == '__main__':
    main()
