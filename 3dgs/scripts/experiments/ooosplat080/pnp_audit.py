"""Read-only local-map PnP diagnostic, not a production pose-repair algorithm.

Export verified COLMAP correspondences, independently track held-out map points
in paired undistorted RGB, then run the official PyCOLMAP LO-RANSAC/refinement
used by HLOC. No camera, track, database or image is modified. A better fit is
evidence to investigate, not ground truth and not permission to replace poses.
The three phases use the existing PyCOLMAP/OpenCV environments separately.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3

import numpy as np

from artifact_io import digest, save

MAX_IMAGE_ID = 2147483647


def oriented_matches(connection, query, anchor):
    if query == anchor:
        raise ValueError("Self matches are not independent evidence")
    lo, hi = sorted((query, anchor))
    row = connection.execute("SELECT rows,cols,data FROM two_view_geometries WHERE pair_id=?",
                             (lo * MAX_IMAGE_ID + hi,)).fetchone()
    if row is None or row[0] == 0:
        return np.empty((0, 2), dtype=np.uint32)
    rows, cols, blob = row
    if cols != 2 or len(blob) != rows * cols * 4:
        raise ValueError("Malformed verified matching data")
    matches = np.frombuffer(blob, dtype="<u4").reshape(rows, cols).copy()
    return matches if query == lo else matches[:, ::-1]


def unique_correspondences(rows):
    # Preserve real one-to-many 2D-to-3D ambiguity, as HLOC does; do not give
    # repeated anchor observations of the same (query feature, map point) weight.
    return sorted({(int(query_index), int(point_id)) for query_index, point_id in rows})


def holdout(point_id):
    # Map-point identity, not row index: the same point can never leak from a
    # second anchor into the fitting pool. Deterministic and unrelated to error.
    return int(point_id) % 5 == 0


def covisibility_clusters(anchors):
    """HLOC-style components induced by the retrieved reference subset.

    Share at least one real map-point ID. A route through an unselected image
    does not merge references; a globally connected SfM is not one local pool.
    This diagnostic adds no temporal cutoff or new geometric acceptance gate.
    """
    names = [anchor["anchor"] for anchor in anchors]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate reference image")
    owners = {}
    for i, anchor in enumerate(anchors):
        for point in set(anchor["map_point_ids"]):
            owners.setdefault(point, []).append(i)
    visited, clusters = set(), []
    for i in range(len(anchors)):
        if i in visited:
            continue
        queue, members, expanded_points = [i], [], set()
        while queue:
            j = queue.pop()
            if j in visited:
                continue
            visited.add(j)
            members.append(j)
            for point in set(anchors[j]["map_point_ids"]):
                if point in expanded_points:
                    continue
                expanded_points.add(point)
                queue.extend(owner for owner in owners[point] if owner not in visited)
        clusters.append([anchors[j] for j in sorted(members)])
    return sorted(clusters, key=lambda members: -len(members))


def candidate_groups(anchors, use_clusters):
    groups = {f"offset{row['offset']:+d}": [row] for row in anchors if abs(row["offset"]) <= 2}
    groups["combined"] = anchors
    if use_clusters:
        groups.update({f"covisibility_cluster{i}": cluster for i, cluster in enumerate(covisibility_clusters(anchors))})
    return groups


def errors(matrix, intrinsics, points, pixels):
    points, pixels = np.asarray(points), np.asarray(pixels)
    if len(points) == 0:
        return {"count": 0, "positive_depth_fraction": None, "median_px": None, "p95_px": None}
    xyz = points @ np.asarray(matrix)[:3, :3].T + np.asarray(matrix)[:3, 3]
    positive = xyz[:, 2] > 1e-10
    projected = xyz @ np.asarray(intrinsics).T
    residual = np.linalg.norm(projected[positive, :2] / projected[positive, 2:] - pixels[positive], axis=1)
    return {"count": len(points), "positive_depth_fraction": float(positive.mean()),
            "median_px": float(np.median(residual)) if len(residual) else None,
            "p95_px": float(np.percentile(residual, 95)) if len(residual) else None}


def export(args):
    import pycolmap
    root = args.output.resolve()
    root.mkdir(exist_ok=False)
    paths = [args.database, *args.raw_model.glob("*.bin"), *args.model.glob("*.bin")]
    before = {str(path.resolve()): digest(path) for path in paths}
    reconstruction, raw = pycolmap.Reconstruction(args.model), pycolmap.Reconstruction(args.raw_model)
    names = json.loads(args.order.read_text())
    if len(names) != len(set(names)):
        raise ValueError("Duplicate prepared image name")
    by_name = {image.name: image for image in reconstruction.images.values()}
    index_by_name = {name: index for index, name in enumerate(names)}
    by_id = {image.image_id: image for image in reconstruction.images.values()}
    cameras = json.loads(args.cameras.read_text())
    times = cameras["frame_timestamps"]
    cases = []
    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        for index in args.positions:
            if not 0 <= index < len(names):
                raise ValueError("Target outside complete prepared order")
            name = names[index]
            if name not in by_name:
                cases.append({"index": index, "name": name, "status": "unregistered"})
                continue
            query = by_name[name]
            camera = reconstruction.cameras[query.camera_id]
            if camera.model_name not in {"PINHOLE", "SIMPLE_PINHOLE"}:
                raise ValueError("Diagnostic RGB and model must be paired-undistorted")
            involved = [query]
            anchors = []
            for offset in (-2, -1, 1, 2):
                if 0 <= index + offset < len(names) and names[index + offset] in by_name:
                    anchor = by_name[names[index + offset]]
                    involved.append(anchor)
                    anchors.append((offset, anchor))
            if args.reference_mode == "verified_all":
                # Read exactly the native verified candidate pairs. No newly
                # retrieved/matched image, learned feature or fabricated edge.
                rows = connection.execute("SELECT pair_id FROM two_view_geometries WHERE rows>0 AND "
                    "(pair_id / ? = ? OR pair_id % ? = ?)",
                    (MAX_IMAGE_ID, query.image_id, MAX_IMAGE_ID, query.image_id)).fetchall()
                ids = set()
                for pair_id, in rows:
                    lo, hi = divmod(pair_id, MAX_IMAGE_ID)
                    ids.add(hi if query.image_id == lo else lo)
                anchors = [(index_by_name[by_id[i].name] - index, by_id[i]) for i in sorted(ids) if i in by_id]
                involved = [query, *(anchor for _, anchor in anchors)]
            for image in involved:
                row = connection.execute("SELECT name FROM images WHERE image_id=?", (image.image_id,)).fetchone()
                feature = connection.execute("SELECT rows,cols,data FROM keypoints WHERE image_id=?", (image.image_id,)).fetchone()
                original = raw.images[image.image_id]
                assert row == (image.name,) and original.name == image.name
                assert feature[0] == len(image.points2D) == len(original.points2D)
                keypoints = np.frombuffer(feature[2], dtype="<f4").reshape(feature[0], feature[1])
                assert np.allclose(keypoints[:, :2], [point.xy for point in original.points2D], atol=1e-3)
                assert [point.point3D_id for point in image.points2D] == [point.point3D_id for point in original.points2D]
            candidate_rows, validation = [], []
            for offset, anchor in anchors:
                correspondences = []
                for query_index, anchor_index in oriented_matches(connection, query.image_id, anchor.image_id):
                    point = anchor.points2D[int(anchor_index)]
                    if point.has_point3D():
                        correspondences.append((int(query_index), int(point.point3D_id)))
                candidate_rows.append({"offset": offset, "anchor": anchor.name, "pairs": unique_correspondences(correspondences),
                    "map_point_ids": [int(point.point3D_id) for point in anchor.points2D if point.has_point3D()]})
                if abs(offset) > 2:
                    continue  # Independent RGB validation remains adjacent.
                tracks = [(int(point.point3D_id), point.xy.tolist()) for point in anchor.points2D
                          if point.has_point3D() and holdout(point.point3D_id)]
                if len(tracks) > 1200:
                    sample = np.random.default_rng(42).choice(len(tracks), 1200, replace=False)
                    tracks = [tracks[i] for i in sorted(sample)]
                validation.append({"anchor": anchor.name, "offset": offset,
                    "path": str((args.images / anchor.name).resolve()), "tracks": tracks})
            all_ids = {point for row in candidate_rows for _, point in row["pairs"]}
            all_ids.update(point for row in validation for point, _ in row["tracks"])
            matrix = np.eye(4)
            matrix[:3] = query.cam_from_world().matrix()
            cases.append({"index": index, "name": name, "status": "exported", "timestamp": times[name],
                "path": str((args.images / name).resolve()), "camera_id": query.camera_id,
                "pixel_scale_from_raw": max(camera.width, camera.height) / max(raw.cameras[query.camera_id].width, raw.cameras[query.camera_id].height),
                "K": camera.calibration_matrix().tolist(), "original_w2c": matrix.tolist(),
                "query_xy": [point.xy.tolist() for point in query.points2D],
                "points3D": {str(point): reconstruction.points3D[point].xyz.tolist() for point in all_ids},
                "anchor_candidates": candidate_rows, "independent_validation": validation})
    assert before == {path: digest(Path(path)) for path in before}
    save(root / "export.json", {"source_hashes": before, "cases": cases, "model": str(args.model.resolve()),
        "reference_mode": args.reference_mode,
        "source_unchanged": True, "scope": "read-only localization probe; no pose changes, training or frame filtering"})


def track(args):
    import cv2
    cv2.setNumThreads(4)
    data = json.loads((args.output / "export.json").read_text())
    cases = []
    for case in data["cases"]:
        if case["status"] != "exported":
            continue
        target = cv2.imread(case["path"], cv2.IMREAD_GRAYSCALE)
        if target is None:
            raise ValueError("Reference image missing")
        rows = []
        for anchor in case["independent_validation"]:
            image = cv2.imread(anchor["path"], cv2.IMREAD_GRAYSCALE)
            if image is None or image.shape != target.shape:
                raise ValueError("Missing or differently sized paired RGB")
            ids = [point for point, _ in anchor["tracks"]]
            pixels = np.array([xy for _, xy in anchor["tracks"]], dtype=np.float32).reshape(-1, 1, 2)
            kept = []
            if len(pixels):
                forward, good1, _ = cv2.calcOpticalFlowPyrLK(image, target, pixels, None, winSize=(31, 31), maxLevel=4)
                if forward is not None:
                    back, good2, _ = cv2.calcOpticalFlowPyrLK(target, image, forward, None, winSize=(31, 31), maxLevel=4)
                    if back is not None:
                        ok = (good1.ravel() == 1) & (good2.ravel() == 1) & (np.linalg.norm(back[:, 0] - pixels[:, 0], axis=1) <= 1)
                        ok &= np.isfinite(forward[:, 0]).all(axis=1)
                        ok &= (forward[:, 0] >= 0).all(axis=1) & (forward[:, 0, 0] < target.shape[1]) & (forward[:, 0, 1] < target.shape[0])
                        kept = [[ids[i], forward[i, 0].tolist()] for i in np.flatnonzero(ok)]
            rows.append({"anchor": anchor["anchor"], "offset": anchor["offset"], "input_tracks": len(ids), "observed": kept})
        cases.append({"index": case["index"], "anchors": rows})
    save(args.output / "tracks.json", {"fb_tolerance_px": 1, "held_out_point_ids_mod5": 0,
        "fitted_to_optical_flow": False, "pose_ground_truth": False, "cases": cases})


def estimate(args):
    import pycolmap
    data = json.loads((args.output / "export.json").read_text())
    tracks = {row["index"]: row["anchors"] for row in json.loads((args.output / "tracks.json").read_text())["cases"]}
    reconstruction = pycolmap.Reconstruction(data["model"])
    results = []
    for case in data["cases"]:
        if case["status"] != "exported":
            continue
        camera = reconstruction.cameras[case["camera_id"]]
        before = camera.params.copy()
        validation = tracks[case["index"]]
        def evaluate(matrix):
            return [{"anchor": row["anchor"], "offset": row["offset"],
                     **errors(matrix, case["K"], [case["points3D"][str(point)] for point, _ in row["observed"]],
                              [xy for _, xy in row["observed"]])} for row in validation]
        probes = []
        groups = candidate_groups(case["anchor_candidates"], data.get("reference_mode") == "verified_all")
        for label, anchors in groups.items():
            pairs = unique_correspondences(pair for row in anchors for pair in row["pairs"] if not holdout(pair[1]))
            result = None
            if len(pairs) >= 4:
                options = pycolmap.AbsolutePoseEstimationOptions()
                options.ransac.max_error = 12 * case["pixel_scale_from_raw"]
                options.ransac.random_seed = 42
                result = pycolmap.estimate_and_refine_absolute_pose(
                    np.array([case["query_xy"][i] for i, _ in pairs]),
                    np.array([case["points3D"][str(point)] for _, point in pairs]), camera,
                    estimation_options=options,
                    refinement_options=pycolmap.AbsolutePoseRefinementOptions())
            row = {"label": label, "fit_correspondences": len(pairs), "status": "estimated" if result else "no_pose",
                "reference_count": len(anchors), "reference_offsets": [row["offset"] for row in anchors]}
            if result:
                matrix = np.eye(4)
                matrix[:3] = result["cam_from_world"].matrix()
                rotation = matrix[:3, :3] @ np.array(case["original_w2c"])[:3, :3].T
                row.update(w2c=matrix.tolist(), inliers=int(result["num_inliers"]),
                    rotation_change_degrees=float(np.degrees(np.arccos(np.clip((np.trace(rotation) - 1) / 2, -1, 1)))),
                    held_out_klt=evaluate(matrix))
            probes.append(row)
        assert np.array_equal(before, camera.params)
        results.append({"index": case["index"], "name": case["name"], "timestamp": case["timestamp"],
            "original_held_out_klt": evaluate(case["original_w2c"]), "probes": probes})
    assert data["source_hashes"] == {path: digest(Path(path)) for path in data["source_hashes"]}
    save(args.output / "report.json", {"source_unchanged": True, "pose_ground_truth": False,
        "pose_changes_applied": False, "camera_intrinsics_fixed": True,
        "fit": "official PyCOLMAP LO-RANSAC+refinement; verified local-anchor feature matches; ID-heldout map points excluded",
        "validation": "independent forward/back KLT of withheld map points; can fail on repetitive texture, not 3D truth",
        "cases": results})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["export", "track", "estimate"])
    parser.add_argument("output", type=Path)
    for name in ("model", "raw-model", "images", "database", "order", "cameras"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--positions", type=int, nargs="+", default=[])
    parser.add_argument("--reference-mode", choices=["adjacent", "verified_all"], default="adjacent")
    args = parser.parse_args()
    if args.phase == "export" and not all((args.model, args.raw_model, args.images, args.database, args.order, args.cameras, args.positions)):
        parser.error("Export requires all source paths and explicit prepared-order indices")
    {"export": export, "track": track, "estimate": estimate}[args.phase](args)


if __name__ == "__main__":
    main()
