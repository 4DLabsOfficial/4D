"""Experimental frozen-map relocalization, not enabled by the production API.

Use native verified matches and HLOC-style covisibility/PyCOLMAP hypotheses.
Every proposal sees the SAME frozen source map. This writes a NEW derived model
with pending old point tracks: it MUST be retriangulated before BA or training.
No source image, database, camera, point, or existing model is written to.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import time

import numpy as np

from pnp_audit import MAX_IMAGE_ID, covisibility_clusters, digest, oriented_matches, save, unique_correspondences


def decode_pair(pair_id):
    lo, hi = divmod(int(pair_id), MAX_IMAGE_ID)
    if not 0 < lo < hi < MAX_IMAGE_ID:
        raise ValueError("Invalid COLMAP image pair")
    return lo, hi


def support(camera, matrix, xyz, pixels, max_error):
    """Use actual camera projection, including radial distortion and cheirality."""
    xyz, pixels = np.asarray(xyz, dtype=np.float64), np.asarray(pixels, dtype=np.float64)
    if len(xyz) == 0:
        return np.zeros(0, dtype=bool)
    projected = camera.img_from_cam(np.ascontiguousarray(xyz @ matrix[:3, :3].T + matrix[:3, 3]))
    residual = np.linalg.norm(projected - pixels, axis=1)
    return np.isfinite(residual) & (residual <= max_error)


def accepted_candidate(current_support, candidates, minimum_inliers, minimum_ratio):
    """Same-pool support comparison; keep the original on ties/failure.

    Candidate generation is HLOC-style; this extra non-regression comparison is
    our explicit experiment, NOT an upstream HLOC/OOOSplat default. No photo is
    removed and a failed localization leaves its source estimate unchanged.
    """
    best, score = None, int(np.count_nonzero(current_support))
    total = len(current_support)
    for candidate in candidates:
        inliers = int(np.count_nonzero(candidate["support"]))
        if len(candidate["support"]) != total:
            raise ValueError("Incomparable correspondence pools")
        if inliers >= minimum_inliers and inliers >= minimum_ratio * total and inliers > score:
            best, score = candidate, inliers
    return best


def main():
    import pycolmap
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("database", type=Path)
    parser.add_argument("order", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--control-model", type=Path,
                        help="Actual native training sparse model for whole-map source identity verification")
    args = parser.parse_args()
    args.output.mkdir(exist_ok=False)
    paths = [args.database, *args.model.glob("*.bin")]
    before = {str(path.resolve()): digest(path) for path in paths}
    started = time.monotonic()
    frozen, proposal = pycolmap.Reconstruction(args.model), pycolmap.Reconstruction(args.model)
    if args.control_model is not None:
        from source_model import validate_models
        control_paths = list(args.control_model.glob("*.bin"))
        before.update({str(path.resolve()): digest(path) for path in control_paths})
        identity = validate_models(frozen, pycolmap.Reconstruction(args.control_model))
        save(args.output / "source-model-identity.json", identity)
    names = json.loads(args.order.read_text())
    if len(names) != len(set(names)):
        raise ValueError("Duplicate prepared-order identity")
    indices = {name: i for i, name in enumerate(names)}
    if not {image.name for image in frozen.images.values()} <= set(names):
        raise ValueError("Source model outside complete input inventory")
    mapper = pycolmap.IncrementalMapperOptions()
    # Use actual COLMAP acceptance defaults, not a new image quality gate.
    limits = {"max_error": mapper.abs_pose_max_error,
              "minimum_inliers": mapper.abs_pose_min_num_inliers,
              "minimum_ratio": mapper.abs_pose_min_inlier_ratio}
    save(args.output / "intent.json", {"source_hashes": before, "limits": limits,
        "source_model": str(args.model.resolve()), "source_database": str(args.database.resolve()),
        "source_order": str(args.order.resolve()),
        "control_model": str(args.control_model.resolve()) if args.control_model is not None else None,
        "source_map_frozen_for_all_queries": True, "point_tracks_pending_retriangulation": True,
        "source_frames_removed": False, "all_prepared_images": len(names),
        "source_registered_images": len(frozen.images)})
    point_xyz = {int(i): point.xyz.copy() for i, point in frozen.points3D.items()}
    point_ids = {int(i): np.array([point.point3D_id if point.has_point3D() else -1 for point in image.points2D], dtype=np.int64)
                 for i, image in frozen.images.items()}
    anchor_rows = {int(i): {"anchor": image.name, "map_point_ids": point_ids[i][point_ids[i] >= 0].tolist(), "image_id": int(i)}
                   for i, image in frozen.images.items()}
    neighbors = {i: set() for i in point_ids}
    rows = []
    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        for pair_id, in connection.execute("SELECT pair_id FROM two_view_geometries WHERE rows>0"):
            lo, hi = decode_pair(pair_id)
            if lo in neighbors and hi in neighbors:
                neighbors[lo].add(hi)
                neighbors[hi].add(lo)
        for counter, image in enumerate(sorted(frozen.images.values(), key=lambda image: indices[image.name]), 1):
            image_id = image.image_id
            camera = frozen.cameras[image.camera_id]
            db_name = connection.execute("SELECT name FROM images WHERE image_id=?", (image_id,)).fetchone()
            raw = connection.execute("SELECT rows,cols,data FROM keypoints WHERE image_id=?", (image_id,)).fetchone()
            assert db_name == (image.name,) and raw[0] == len(image.points2D)
            pixels = np.frombuffer(raw[2], dtype="<f4").reshape(raw[0], raw[1])[:, :2].astype(np.float64)
            assert np.allclose(pixels, [point.xy for point in image.points2D], atol=1e-3)
            references, pairs_by_id = [], {}
            for reference_id in sorted(neighbors[image_id]):
                matches = oriented_matches(connection, image_id, reference_id)
                ids = point_ids[reference_id][matches[:, 1]]
                valid = ids >= 0
                pairs_by_id[reference_id] = list(zip(matches[valid, 0].tolist(), ids[valid].tolist()))
                references.append(anchor_rows[reference_id])
            clusters = covisibility_clusters(references)
            all_pairs = unique_correspondences(pair for pairs in pairs_by_id.values() for pair in pairs)
            report = {"index": indices[image.name], "name": image.name, "reference_count": len(references),
                      "cluster_sizes": [len(cluster) for cluster in clusters], "correspondences": len(all_pairs),
                      "pose_changed": False, "reason": "no_better_supported_localization"}
            if all_pairs:
                xyz = np.array([point_xyz[point] for _, point in all_pairs])
                xy = pixels[[index for index, _ in all_pairs]]
                original = image.cam_from_world().matrix()
                original_inliers = support(camera, original, xyz, xy, limits["max_error"])
                options = pycolmap.AbsolutePoseEstimationOptions()
                options.ransac.max_error = limits["max_error"]
                options.ransac.random_seed = 42
                candidates = []
                groups = [("combined", references), *((f"cluster{i}", cluster) for i, cluster in enumerate(clusters))]
                # Do not solve an identical sole cluster twice.
                if len(clusters) == 1:
                    groups = groups[:1]
                for label, cluster in groups:
                    pairs = unique_correspondences(pair for reference in cluster for pair in pairs_by_id[reference["image_id"]])
                    if len(pairs) < 4:
                        continue
                    result = pycolmap.estimate_and_refine_absolute_pose(
                        pixels[[index for index, _ in pairs]], np.array([point_xyz[point] for _, point in pairs]), camera,
                        estimation_options=options, refinement_options=pycolmap.AbsolutePoseRefinementOptions())
                    if result is None:
                        continue
                    transform = result["cam_from_world"]
                    candidates.append({"label": label, "transform": transform,
                        "support": support(camera, transform.matrix(), xyz, xy, limits["max_error"])})
                best = accepted_candidate(original_inliers, candidates, limits["minimum_inliers"], limits["minimum_ratio"])
                report.update(original_support=int(original_inliers.sum()), hypotheses=len(candidates))
                if best is not None:
                    proposal.frames[image.frame_id].set_cam_from_world(image.camera_id, best["transform"])
                    matrix = best["transform"].matrix()
                    rotation = matrix[:3, :3] @ original[:3, :3].T
                    report.update(pose_changed=True, reason="strictly_better_same_pool_support", selected=best["label"],
                        new_support=int(best["support"].sum()),
                        rotation_change_degrees=float(np.degrees(np.arccos(np.clip((np.trace(rotation)-1)/2, -1, 1)))))
            rows.append(report)
            if counter % 20 == 0 or counter == len(frozen.images):
                print(json.dumps({"processed": counter, "total": len(frozen.images),
                    "poses_updated": sum(row["pose_changed"] for row in rows), "elapsed_seconds": time.monotonic()-started}), flush=True)
    assert len(proposal.images) == len(frozen.images)
    assert all(np.array_equal(camera.params, frozen.cameras[i].params) for i, camera in proposal.cameras.items())
    assert all(np.isfinite(image.cam_from_world().matrix()).all() for image in proposal.images.values())
    pending = args.output / "proposal-pending-triangulation"
    pending.mkdir()
    proposal.write(pending)
    assert before == {path: digest(Path(path)) for path in before}
    save(args.output / "localization.json", {"source_unchanged": True, "intrinsics_unchanged": True,
        "registered_count_unchanged": True, "source_registered_images": len(frozen.images),
        "point_tracks_pending_retriangulation": True, "training_permitted": False,
        "elapsed_seconds": time.monotonic()-started, "poses_updated": sum(row["pose_changed"] for row in rows), "images": rows})


if __name__ == "__main__":
    main()
