"""Independent temporal-image evidence for estimated SfM poses (CPU only).

KLT/homography is not a 3D pose ground truth. This tool never filters a camera,
adds matches, changes a model, or gates training. Missing/textureless evidence
is unknown, never a zero-error success. Full prepared order is explicit so a
gap of unregistered frames is not mistaken for an adjacent video observation.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

PIXEL_CONVENTION = 'COLMAP corner-origin; OpenCV KLT centers shifted +0.5 after explicit-size resize v2'


def opencv_to_colmap(points):
    """Convert observations, NOT already-corner-origin COLMAP SIFT features."""
    points = np.asarray(points, dtype=np.float64)
    if points.ndim != 2 or points.shape[1] != 2 or not np.isfinite(points).all():
        raise ValueError('Expected finite OpenCV (N,2) center-origin coordinates')
    return points + .5


def resize_for_colmap(image, view, max_edge=640):
    """Explicit integer output size and matching corner-origin pixel K.

    Passing only fx/fy to OpenCV can use their unrounded scale while rounding
    the output dimensions. Use explicit dsize so both paths use the SAME scale.
    KLT observations still need opencv_to_colmap after tracking resized pixels.
    """
    import cv2
    if max_edge < 1 or image.shape[:2] != (view['height'], view['width']):
        raise ValueError('Paired reference dimensions differ from their pixel calibration')
    factor = min(1., max_edge / max(image.shape[:2]))
    height, width = image.shape[:2]
    shape = (max(1, round(width * factor)), max(1, round(height * factor)))
    resized = cv2.resize(image, shape, interpolation=cv2.INTER_AREA)
    k = np.array(view['K'], dtype=np.float64, copy=True)
    if k.shape != (3, 3) or not np.isfinite(k).all():
        raise ValueError('Expected finite paired pinhole calibration')
    k[0] *= shape[0] / width
    k[1] *= shape[1] / height
    return resized, k


def adjacent_pairs(prepared_names, views):
    names = [view["name"] for view in views]
    if len(prepared_names) != len(set(prepared_names)) or len(names) != len(set(names)):
        raise ValueError("Duplicate source names")
    by_name = {view["name"]: view for view in views}
    if not set(by_name) <= set(prepared_names):
        raise ValueError("Camera absent from the complete prepared order")
    for first, second in zip(prepared_names, prepared_names[1:]):
        if first in by_name and second in by_name:
            if by_name[second]["timestamp"] <= by_name[first]["timestamp"]:
                raise ValueError("Real video timestamps must be strictly increasing")
            yield by_name[first], by_name[second]


def epipolar_errors(first, second, k1, k2, w2c1, w2c2):
    """Sampson pixel residuals; zero-baseline poses have no such test."""
    first, second = np.asarray(first), np.asarray(second)
    if first.shape != second.shape or first.ndim != 2 or first.shape[1] != 2:
        raise ValueError("Expected paired (N,2) pixel observations")
    arrays = [first, second, k1, k2, w2c1, w2c2]
    if not all(np.isfinite(array).all() for array in arrays):
        raise ValueError("Nonfinite diagnostic input")
    relative = np.asarray(w2c2) @ np.linalg.inv(w2c1)
    t = relative[:3, 3]
    length = np.linalg.norm(t)
    if length <= 1e-10:
        return None
    x, y, z = t / length
    skew = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    fundamental = np.linalg.inv(k2).T @ skew @ relative[:3, :3] @ np.linalg.inv(k1)
    aa, bb = np.c_[first, np.ones(len(first))], np.c_[second, np.ones(len(second))]
    fa, fb = aa @ fundamental.T, bb @ fundamental
    denominator = np.sqrt(np.sum(fa[:, :2]**2 + fb[:, :2]**2, axis=1))
    residual = abs(np.sum(bb * fa, axis=1))
    return np.divide(residual, denominator, out=np.full(len(first), np.nan), where=denominator > 1e-15)


def fit_plane(first, second):
    # A weakly textured image is a legitimate diagnostic outcome, not a reason
    # to crash OpenCV or invent a homography from fewer than four tracks.
    if len(first) < 4:
        return None, None
    import cv2
    return cv2.findHomography(first, second, cv2.RANSAC, 2, maxIters=5000, confidence=.999)


def summarize(values):
    if values is None:
        return {"count": 0, "median_px": None, "p95_px": None}
    finite = np.asarray(values)
    finite = finite[np.isfinite(finite)]
    return {"count": len(finite), "median_px": float(np.median(finite)) if len(finite) else None,
            "p95_px": float(np.percentile(finite, 95)) if len(finite) else None}


def inspect_pair(a, b):
    import cv2
    images, intrinsics = [], []
    for view in (a, b):
        image = cv2.imread(view["path"], cv2.IMREAD_GRAYSCALE)
        if image is None:
            return {"status": "reference_image_unavailable"}
        image, k = resize_for_colmap(image, view)
        images.append(image)
        intrinsics.append(k)
    if images[0].shape != images[1].shape:
        return {"status": "different_image_shapes"}
    points = cv2.goodFeaturesToTrack(images[0], 1500, .01, 7)
    if points is None:
        return {"status": "no_trackable_points"}
    forward, good1, _ = cv2.calcOpticalFlowPyrLK(images[0], images[1], points, None, winSize=(31, 31), maxLevel=4)
    if forward is None:
        return {"status": "no_forward_tracks"}
    backward, good2, _ = cv2.calcOpticalFlowPyrLK(images[1], images[0], forward, None, winSize=(31, 31), maxLevel=4)
    if backward is None:
        return {"status": "no_backward_tracks"}
    keep = (good1.ravel() == 1) & (good2.ravel() == 1) & (np.linalg.norm(points[:, 0] - backward[:, 0], axis=1) <= 1)
    first, second = points[:, 0][keep], forward[:, 0][keep]
    h, mask = fit_plane(first, second)
    errors = epipolar_errors(opencv_to_colmap(first), opencv_to_colmap(second),
                             *intrinsics, np.array(a["w2c"]), np.array(b["w2c"]))
    relative = np.array(b["w2c"]) @ np.linalg.inv(a["w2c"])
    return {"status": "zero_baseline_no_epipolar_test" if errors is None else ("observed" if len(first) else "no_consistent_tracks"),
        "analysis_long_edge": 640, "pixel_convention": PIXEL_CONVENTION, "klt_fb_tracks": len(first),
        "sfm_relative_rotation_degrees": float(np.degrees(np.arccos(np.clip((np.trace(relative[:3, :3])-1)/2, -1, 1)))),
        "sampson": summarize(errors), "homography_inlier_fraction": float(mask.mean()) if mask is not None else None,
        "homography_image_rotation_degrees_not_3d_pose": float(np.degrees(np.arctan2(h[1, 0], h[0, 0]))) if h is not None else None,
        "plane_consistent_sampson": summarize(errors[mask.ravel() == 1]) if mask is not None and errors is not None else summarize(None)}


def audit(views, prepared_names):
    import cv2
    cv2.setNumThreads(4)
    cv2.setRNGSeed(42)
    rows = []
    for a, b in adjacent_pairs(prepared_names, views):
        rows.append({"first": a["name"], "second": b["name"], "timestamp": a["timestamp"],
            "elapsed_video_seconds": b["timestamp"] - a["timestamp"], **inspect_pair(a, b)})
    return {"read_only": True, "camera_filtering_applied": False, "training_gated": False,
        "pixel_convention": PIXEL_CONVENTION,
        "independent_tracks_imported": False, "pose_ground_truth": False,
        "prepared_images": len(prepared_names), "registered_images": len(views),
        "possible_adjacent_pairs": max(0, len(prepared_names)-1), "observed_adjacent_pairs": len(rows),
        "pairing_scope": "only consecutive frames in the COMPLETE prepared order; no jump over missing frames",
        "pairs": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cameras", type=Path)
    parser.add_argument("ordered_names", type=Path, help="JSON list of all prepared names, not just registered ones")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("Use a new diagnostic output; keep previous evidence")
    report = audit(json.loads(args.cameras.read_text())["views"], json.loads(args.ordered_names.read_text()))
    with args.output.open("x") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
    print(json.dumps({key: value for key, value in report.items() if key != "pairs"}))


if __name__ == "__main__":
    main()
