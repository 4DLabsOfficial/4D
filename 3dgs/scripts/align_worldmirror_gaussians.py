#!/usr/bin/env python3
"""Align WorldMirror cameras/Gaussians to an independent COLMAP model.

WorldMirror is retained as a dense 3D Gaussian prior, but its predicted camera
trajectory is not used as a hard constraint. Instead, matching image identities
(or video times for legacy video inputs) in an independently reconstructed COLMAP capture provide camera-center
correspondences.  A robust Sim(3) maps the WorldMirror coordinate system into
the COLMAP coordinate system and is then applied to every Gaussian.

The input Gaussian PLY is expected to use the Graphdeco binary layout emitted
by WorldMirror (17 float32 values per vertex, quaternion order wxyz).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pycolmap

IMAGE_INDEX = re.compile(r"^(\d+)$")
EXPECTED_PROPERTIES = (
    "x",
    "y",
    "z",
    "nx",
    "ny",
    "nz",
    "f_dc_0",
    "f_dc_1",
    "f_dc_2",
    "opacity",
    "scale_0",
    "scale_1",
    "scale_2",
    "rot_0",
    "rot_1",
    "rot_2",
    "rot_3",
)


@dataclass(frozen=True)
class Similarity:
    scale: float
    rotation: np.ndarray
    translation: np.ndarray

    def apply(self, points: np.ndarray) -> np.ndarray:
        return self.scale * (points @ self.rotation.T) + self.translation


def _camera_pose(image: pycolmap.Image) -> tuple[np.ndarray, np.ndarray]:
    camera_to_world = np.asarray(
        image.cam_from_world().inverse().matrix(), dtype=np.float64
    )
    return camera_to_world[:, 3], camera_to_world[:, :3]


def _estimate_similarity(source: np.ndarray, target: np.ndarray) -> Similarity:
    if source.shape != target.shape or source.ndim != 2 or source.shape[1] != 3:
        raise ValueError("source and target must both have shape [N, 3]")
    if len(source) < 3:
        raise ValueError("at least three points are required for Sim(3)")

    source_mean = source.mean(axis=0)
    target_mean = target.mean(axis=0)
    source_centered = source - source_mean
    target_centered = target - target_mean
    source_variance = float(np.mean(np.sum(source_centered**2, axis=1)))
    target_variance = float(np.mean(np.sum(target_centered**2, axis=1)))
    if source_variance <= np.finfo(np.float64).eps:
        raise ValueError("source camera centers are degenerate")
    if target_variance <= np.finfo(np.float64).eps:
        raise ValueError(
            "target camera centers are degenerate; the capture has insufficient translation"
        )

    covariance = target_centered.T @ source_centered / len(source)
    left, singular_values, right_t = np.linalg.svd(covariance)
    signs = np.ones(3, dtype=np.float64)
    if np.linalg.det(left @ right_t) < 0:
        signs[-1] = -1.0
    rotation = left @ np.diag(signs) @ right_t
    scale = float(np.dot(singular_values, signs) / source_variance)
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError(f"invalid similarity scale: {scale}")
    translation = target_mean - scale * (rotation @ source_mean)
    return Similarity(scale=scale, rotation=rotation, translation=translation)


def _estimate_oriented_similarity(
    source: np.ndarray,
    target: np.ndarray,
    source_rotations: np.ndarray,
    target_rotations: np.ndarray,
) -> Similarity:
    """Estimate Sim(3) with rotation constrained by camera orientations.

    Camera centers alone poorly constrain rotation when a short capture follows
    an almost straight or planar path.  Each camera pair independently observes
    the global coordinate rotation as ``R_target @ R_source.T``.  Averaging
    these rotations on SO(3), then fitting scale and translation, removes that
    degeneracy while retaining the metric camera-center fit.
    """
    if source.shape != target.shape or source.ndim != 2 or source.shape[1] != 3:
        raise ValueError("source and target must both have shape [N, 3]")
    if source_rotations.shape != target_rotations.shape or source_rotations.shape != (
        len(source),
        3,
        3,
    ):
        raise ValueError("camera rotations must both have shape [N, 3, 3]")
    if len(source) < 3:
        raise ValueError("at least three poses are required for oriented Sim(3)")

    relative_sum = np.einsum(
        "nij,nkj->ik", target_rotations, source_rotations
    )
    left, _, right_t = np.linalg.svd(relative_sum)
    signs = np.ones(3, dtype=np.float64)
    if np.linalg.det(left @ right_t) < 0:
        signs[-1] = -1.0
    rotation = left @ np.diag(signs) @ right_t

    rotated_source = source @ rotation.T
    source_mean = rotated_source.mean(axis=0)
    target_mean = target.mean(axis=0)
    source_centered = rotated_source - source_mean
    target_centered = target - target_mean
    denominator = float(np.sum(source_centered**2))
    if denominator <= np.finfo(np.float64).eps:
        raise ValueError("source camera centers are degenerate")
    scale = float(np.sum(source_centered * target_centered) / denominator)
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError(f"invalid oriented similarity scale: {scale}")
    translation = target_mean - scale * source_mean
    return Similarity(scale=scale, rotation=rotation, translation=translation)


def _rotation_error_degrees(left: np.ndarray, right: np.ndarray) -> float:
    relative = left.T @ right
    cosine = float(np.clip((np.trace(relative) - 1.0) * 0.5, -1.0, 1.0))
    return math.degrees(math.acos(cosine))


def _robust_similarity(
    source: np.ndarray,
    target: np.ndarray,
    source_rotations: np.ndarray,
    target_rotations: np.ndarray,
    threshold: float,
    iterations: int,
    seed: int,
) -> tuple[Similarity, np.ndarray, np.ndarray]:
    if len(source) < 6:
        raise ValueError("at least six camera correspondences are required")
    generator = np.random.default_rng(seed)
    best_inliers: np.ndarray | None = None
    best_median = math.inf

    for _ in range(iterations):
        indices = generator.choice(len(source), size=3, replace=False)
        try:
            similarity = _estimate_similarity(source[indices], target[indices])
        except (ValueError, np.linalg.LinAlgError):
            continue
        residuals = np.linalg.norm(similarity.apply(source) - target, axis=1)
        inliers = residuals <= threshold
        count = int(inliers.sum())
        if count < 3:
            continue
        median = float(np.median(residuals[inliers]))
        if best_inliers is None or count > int(best_inliers.sum()) or (
            count == int(best_inliers.sum()) and median < best_median
        ):
            best_inliers = inliers
            best_median = median

    if best_inliers is None:
        raise ValueError("RANSAC could not estimate a valid similarity")

    similarity = _estimate_similarity(source[best_inliers], target[best_inliers])
    residuals = np.linalg.norm(similarity.apply(source) - target, axis=1)
    # One robust refinement pass recovers correspondences just outside the
    # initial minimal-sample model while keeping gross temporal mismatches out.
    median = float(np.median(residuals[best_inliers]))
    mad = float(np.median(np.abs(residuals[best_inliers] - median)))
    refined_threshold = min(threshold, max(threshold * 0.25, median + 3.0 * mad))
    refined_inliers = residuals <= refined_threshold
    if int(refined_inliers.sum()) >= 6:
        best_inliers = refined_inliers
        similarity = _estimate_similarity(source[best_inliers], target[best_inliers])
        residuals = np.linalg.norm(similarity.apply(source) - target, axis=1)

    # Once positional RANSAC has rejected temporal mismatches, camera
    # orientations provide a well-constrained global rotation even for a
    # nearly straight short trajectory. Refit once more after recovering any
    # additional center inliers under the original geometric threshold.
    similarity = _estimate_oriented_similarity(
        source[best_inliers],
        target[best_inliers],
        source_rotations[best_inliers],
        target_rotations[best_inliers],
    )
    residuals = np.linalg.norm(similarity.apply(source) - target, axis=1)
    oriented_inliers = residuals <= threshold
    if int(oriented_inliers.sum()) >= 6:
        best_inliers = oriented_inliers
        similarity = _estimate_oriented_similarity(
            source[best_inliers],
            target[best_inliers],
            source_rotations[best_inliers],
            target_rotations[best_inliers],
        )
        residuals = np.linalg.norm(similarity.apply(source) - target, axis=1)
    return similarity, best_inliers, residuals


def _target_images(
    reconstruction: pycolmap.Reconstruction,
) -> dict[str, pycolmap.Image]:
    result: dict[str, pycolmap.Image] = {}
    for image_id in reconstruction.reg_image_ids():
        image = reconstruction.image(image_id)
        name = Path(image.name).name
        if name in result:
            raise SystemExit(f"duplicate target COLMAP image basename: {name}")
        result[name] = image
    if not result:
        raise SystemExit("target COLMAP reconstruction has no registered images")
    return result


def _worldmirror_images(
    reconstruction: pycolmap.Reconstruction, manifest: dict
) -> list[tuple[dict, pycolmap.Image]]:
    entries = list(manifest["worldmirror_frames"])
    images = [
        reconstruction.image(image_id)
        for image_id in sorted(reconstruction.reg_image_ids())
    ]
    if len(entries) != len(images):
        raise SystemExit(
            "WorldMirror camera count does not match the frame manifest: "
            f"{len(images)} != {len(entries)}"
        )
    return list(zip(entries, images, strict=True))


def _correspondences(
    worldmirror: list[tuple[dict, pycolmap.Image]],
    target: dict[str, pycolmap.Image],
    source_fps: float | None,
    target_fps: float,
    index_offset: int,
    max_target_index_distance: int | None,
) -> tuple[np.ndarray, np.ndarray, list[np.ndarray], list[np.ndarray], list[dict]]:
    numeric_target = {
        int(match.group(1)): image
        for name, image in target.items()
        if (match := IMAGE_INDEX.fullmatch(Path(name).stem)) is not None
    }
    available = np.asarray(sorted(numeric_target), dtype=np.int64)
    source_centers: list[np.ndarray] = []
    target_centers: list[np.ndarray] = []
    source_rotations: list[np.ndarray] = []
    target_rotations: list[np.ndarray] = []
    pairs: list[dict] = []

    for entry, source_image in worldmirror:
        source_frame = int(entry["source_frame_index"])
        source_name = Path(str(entry["name"])).name
        if source_name in target:
            target_image = target[source_name]
            predicted = None
            target_index = None
            target_index_distance = 0
            match_mode = "exact-image-name"
        else:
            # Photo datasets have no capture FPS. Missing exact-name matches
            # must not be fabricated from numeric filenames or display speed.
            if source_fps is None or not len(available):
                continue
            predicted = round(source_frame * target_fps / source_fps) + index_offset
            nearest_position = int(np.argmin(np.abs(available - predicted)))
            target_index = int(available[nearest_position])
            target_index_distance = abs(target_index - predicted)
            if (
                max_target_index_distance is not None
                and target_index_distance > max_target_index_distance
            ):
                continue
            target_image = numeric_target[target_index]
            match_mode = "nearest-video-time"
        source_center, source_rotation = _camera_pose(source_image)
        target_center, target_rotation = _camera_pose(target_image)
        source_centers.append(source_center)
        target_centers.append(target_center)
        source_rotations.append(source_rotation)
        target_rotations.append(target_rotation)
        pairs.append(
            {
                "source_frame_index": source_frame,
                "source_image_name": source_name,
                "match_mode": match_mode,
                "predicted_target_index": predicted,
                "target_image_index": target_index,
                "target_index_distance": target_index_distance,
                "target_image_name": target_image.name,
            }
        )
    return (
        np.stack(source_centers) if source_centers else np.empty((0, 3)),
        np.stack(target_centers) if target_centers else np.empty((0, 3)),
        source_rotations,
        target_rotations,
        pairs,
    )


def _matrix_to_quaternion_wxyz(matrix: np.ndarray) -> np.ndarray:
    trace = float(np.trace(matrix))
    if trace > 0:
        root = math.sqrt(trace + 1.0)
        w = 0.5 * root
        factor = 0.5 / root
        x = (matrix[2, 1] - matrix[1, 2]) * factor
        y = (matrix[0, 2] - matrix[2, 0]) * factor
        z = (matrix[1, 0] - matrix[0, 1]) * factor
    else:
        axis = int(np.argmax(np.diag(matrix)))
        if axis == 0:
            root = math.sqrt(max(0.0, 1.0 + matrix[0, 0] - matrix[1, 1] - matrix[2, 2]))
            x = 0.5 * root
            factor = 0.5 / max(root, np.finfo(np.float64).eps)
            y = (matrix[0, 1] + matrix[1, 0]) * factor
            z = (matrix[0, 2] + matrix[2, 0]) * factor
            w = (matrix[2, 1] - matrix[1, 2]) * factor
        elif axis == 1:
            root = math.sqrt(max(0.0, 1.0 - matrix[0, 0] + matrix[1, 1] - matrix[2, 2]))
            y = 0.5 * root
            factor = 0.5 / max(root, np.finfo(np.float64).eps)
            x = (matrix[0, 1] + matrix[1, 0]) * factor
            z = (matrix[1, 2] + matrix[2, 1]) * factor
            w = (matrix[0, 2] - matrix[2, 0]) * factor
        else:
            root = math.sqrt(max(0.0, 1.0 - matrix[0, 0] - matrix[1, 1] + matrix[2, 2]))
            z = 0.5 * root
            factor = 0.5 / max(root, np.finfo(np.float64).eps)
            x = (matrix[0, 2] + matrix[2, 0]) * factor
            y = (matrix[1, 2] + matrix[2, 1]) * factor
            w = (matrix[1, 0] - matrix[0, 1]) * factor
    quaternion = np.asarray([w, x, y, z], dtype=np.float64)
    return quaternion / np.linalg.norm(quaternion)


def _left_multiply_quaternions(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    lw, lx, ly, lz = left
    rw, rx, ry, rz = np.moveaxis(right, -1, 0)
    return np.stack(
        (
            lw * rw - lx * rx - ly * ry - lz * rz,
            lw * rx + lx * rw + ly * rz - lz * ry,
            lw * ry - lx * rz + ly * rw + lz * rx,
            lw * rz + lx * ry - ly * rx + lz * rw,
        ),
        axis=-1,
    )


def _read_ply_header(stream) -> tuple[bytes, int, tuple[str, ...]]:
    header_parts: list[bytes] = []
    vertex_count: int | None = None
    properties: list[str] = []
    while True:
        line = stream.readline()
        if not line:
            raise SystemExit("Gaussian PLY ended before end_header")
        header_parts.append(line)
        decoded = line.decode("ascii").strip()
        fields = decoded.split()
        if fields[:2] == ["element", "vertex"]:
            vertex_count = int(fields[2])
        elif fields[:2] == ["property", "float"]:
            properties.append(fields[2])
        elif decoded == "end_header":
            break
    if vertex_count is None:
        raise SystemExit("Gaussian PLY has no vertex count")
    return b"".join(header_parts), vertex_count, tuple(properties)


def _transform_gaussians(
    source_path: Path,
    output_path: Path,
    similarity: Similarity,
    chunk_vertices: int,
) -> int:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_name(output_path.name + ".tmp")
    if output_path.exists() or temporary_path.exists():
        raise SystemExit(f"refusing to overwrite Gaussian output: {output_path}")

    rotation_quaternion = _matrix_to_quaternion_wxyz(similarity.rotation)
    with source_path.open("rb") as source:
        header, vertex_count, properties = _read_ply_header(source)
        if properties != EXPECTED_PROPERTIES:
            raise SystemExit(
                "unsupported Gaussian PLY properties: "
                f"expected {EXPECTED_PROPERTIES}, got {properties}"
            )
        with temporary_path.open("wb") as output:
            output.write(header)
            remaining = vertex_count
            while remaining:
                count = min(remaining, chunk_vertices)
                values = np.fromfile(source, dtype="<f4", count=count * len(properties))
                if values.size != count * len(properties):
                    raise SystemExit("Gaussian PLY vertex payload is truncated")
                values = values.reshape(count, len(properties))
                positions = values[:, 0:3].astype(np.float64)
                values[:, 0:3] = similarity.apply(positions).astype(np.float32)
                normals = values[:, 3:6].astype(np.float64)
                values[:, 3:6] = (normals @ similarity.rotation.T).astype(np.float32)
                values[:, 10:13] += np.float32(math.log(similarity.scale))
                quaternions = values[:, 13:17].astype(np.float64)
                quaternions = _left_multiply_quaternions(
                    rotation_quaternion, quaternions
                )
                norms = np.linalg.norm(quaternions, axis=1, keepdims=True)
                quaternions /= np.maximum(norms, np.finfo(np.float64).eps)
                values[:, 13:17] = quaternions.astype(np.float32)
                values.astype("<f4", copy=False).tofile(output)
                remaining -= count
    os.replace(temporary_path, output_path)
    return vertex_count


def _matching_source_fps(manifest: dict) -> float | None:
    if manifest.get("input_kind") == "images":
        return None
    try:
        source_fps = float(manifest["source_fps"])
    except (KeyError, TypeError, ValueError) as error:
        raise SystemExit("video input requires a finite positive source FPS") from error
    if not math.isfinite(source_fps) or source_fps <= 0:
        raise SystemExit("video input requires a finite positive source FPS")
    return source_fps


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worldmirror-sparse", type=Path, required=True)
    parser.add_argument("--worldmirror-manifest", type=Path, required=True)
    parser.add_argument("--worldmirror-gaussians", type=Path, required=True)
    parser.add_argument("--target-sparse", type=Path, required=True)
    parser.add_argument("--output-gaussians", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--target-fps", type=float, default=8.0)
    parser.add_argument("--offset-search", type=int, default=3)
    parser.add_argument("--max-target-index-distance", type=int, default=2)
    parser.add_argument("--ransac-iterations", type=int, default=5000)
    parser.add_argument("--inlier-threshold-ratio", type=float, default=0.03)
    parser.add_argument("--min-inliers", type=int, default=20)
    parser.add_argument("--max-median-center-error-ratio", type=float, default=0.02)
    parser.add_argument(
        "--max-median-rotation-error-degrees", type=float, default=3.0
    )
    parser.add_argument("--chunk-vertices", type=int, default=250_000)
    args = parser.parse_args()

    for path in (
        args.worldmirror_sparse,
        args.worldmirror_manifest,
        args.worldmirror_gaussians,
        args.target_sparse,
    ):
        if not path.exists():
            raise SystemExit(f"required input is unavailable: {path}")
    if (
        args.target_fps <= 0
        or args.inlier_threshold_ratio <= 0
        or args.max_target_index_distance < 0
        or args.max_median_center_error_ratio <= 0
        or args.max_median_rotation_error_degrees <= 0
    ):
        raise SystemExit(
            "FPS and geometric error limits must be positive; target index "
            "distance must be non-negative"
        )

    manifest = json.loads(args.worldmirror_manifest.read_text(encoding="utf-8"))
    source_fps = _matching_source_fps(manifest)
    worldmirror_reconstruction = pycolmap.Reconstruction(
        str(args.worldmirror_sparse.resolve())
    )
    target_reconstruction = pycolmap.Reconstruction(str(args.target_sparse.resolve()))
    worldmirror = _worldmirror_images(worldmirror_reconstruction, manifest)
    target = _target_images(target_reconstruction)
    exact_name_matches = sum(
        Path(str(entry["name"])).name in target for entry, _ in worldmirror
    )

    target_centers_all = np.stack([_camera_pose(image)[0] for image in target.values()])
    target_median = np.median(target_centers_all, axis=0)
    scene_radius = float(
        np.median(np.linalg.norm(target_centers_all - target_median, axis=1))
    )
    threshold = max(scene_radius * args.inlier_threshold_ratio, 1e-8)

    best: tuple | None = None
    offset_results: list[dict] = []
    offsets = (
        [0]
        if source_fps is None or exact_name_matches >= 6
        else range(-args.offset_search, args.offset_search + 1)
    )
    for offset in offsets:
        (
            source_centers,
            target_centers,
            source_rotations,
            target_rotations,
            pairs,
        ) = _correspondences(
            worldmirror,
            target,
            source_fps,
            args.target_fps,
            offset,
            args.max_target_index_distance,
        )
        candidate = {"offset": offset, "correspondences": len(source_centers)}
        if len(source_centers) < 6:
            candidate.update({"inliers": 0, "error": "fewer than six correspondences"})
            offset_results.append(candidate)
            continue
        try:
            similarity, inliers, residuals = _robust_similarity(
                source_centers,
                target_centers,
                np.stack(source_rotations),
                np.stack(target_rotations),
                threshold,
                args.ransac_iterations,
                seed=20260921 + offset,
            )
        except (ValueError, np.linalg.LinAlgError) as error:
            candidate.update({"inliers": 0, "error": str(error)})
            offset_results.append(candidate)
            continue
        rotation_errors = np.asarray(
            [
                _rotation_error_degrees(
                    similarity.rotation @ source_rotation, target_rotation
                )
                for source_rotation, target_rotation in zip(
                    source_rotations, target_rotations, strict=True
                )
            ]
        )
        result = {
            **candidate,
            "inliers": int(inliers.sum()),
            "median_center_error": float(np.median(residuals[inliers])),
            "max_center_error": float(np.max(residuals[inliers])),
            "median_rotation_error_degrees": float(
                np.median(rotation_errors[inliers])
            ),
        }
        offset_results.append(result)
        score = (
            -result["inliers"],
            result["median_center_error"] / scene_radius,
            result["median_rotation_error_degrees"],
        )
        if best is None or score < best[0]:
            best = (
                score,
                similarity,
                inliers,
                residuals,
                rotation_errors,
                pairs,
                result,
            )

    if best is None:
        raise SystemExit("no valid Sim(3) candidate from registered target frames")
    _, similarity, inliers, residuals, rotation_errors, pairs, chosen = best
    if int(inliers.sum()) < args.min_inliers:
        raise SystemExit(
            f"too few Sim(3) inliers: {int(inliers.sum())} < {args.min_inliers}"
        )

    median_center_error_ratio = float(
        np.median(residuals[inliers]) / scene_radius
    )
    median_rotation_error_degrees = float(
        np.median(rotation_errors[inliers])
    )
    if median_center_error_ratio > args.max_median_center_error_ratio:
        raise SystemExit(
            "unstable Sim(3) center fit: "
            f"{100.0 * median_center_error_ratio:.2f}% > "
            f"{100.0 * args.max_median_center_error_ratio:.2f}%"
        )
    if (
        median_rotation_error_degrees
        > args.max_median_rotation_error_degrees
    ):
        raise SystemExit(
            "unstable Sim(3) orientation fit: "
            f"{median_rotation_error_degrees:.2f}deg > "
            f"{args.max_median_rotation_error_degrees:.2f}deg"
        )

    vertex_count = _transform_gaussians(
        args.worldmirror_gaussians.resolve(),
        args.output_gaussians.resolve(),
        similarity,
        args.chunk_vertices,
    )
    for index, pair in enumerate(pairs):
        pair["inlier"] = bool(inliers[index])
        pair["center_error"] = float(residuals[index])
        pair["rotation_error_degrees"] = float(rotation_errors[index])

    report = {
        "schema_version": 1,
        "method": (
            "image-identity-camera-poses-ransac-oriented-sim3"
            if source_fps is None else "temporal-camera-poses-ransac-oriented-sim3"
        ),
        "matching_basis": "image-identity" if source_fps is None else "image-identity-or-video-time",
        "worldmirror_cameras": len(worldmirror),
        "target_registered_cameras": len(target),
        "exact_name_correspondences": exact_name_matches,
        "source_fps": source_fps,
        "target_fps": None if source_fps is None else args.target_fps,
        "max_target_index_distance": args.max_target_index_distance,
        "scene_radius": scene_radius,
        "ransac_threshold": threshold,
        "max_median_center_error_ratio": args.max_median_center_error_ratio,
        "max_median_rotation_error_degrees": (
            args.max_median_rotation_error_degrees
        ),
        "offset_candidates": offset_results,
        "chosen_offset": chosen["offset"],
        "inliers": int(inliers.sum()),
        "median_center_error": float(np.median(residuals[inliers])),
        "median_center_error_ratio": median_center_error_ratio,
        "max_center_error": float(np.max(residuals[inliers])),
        "median_rotation_error_degrees": median_rotation_error_degrees,
        "similarity": {
            "scale": similarity.scale,
            "rotation": similarity.rotation.tolist(),
            "translation": similarity.translation.tolist(),
        },
        "gaussians": vertex_count,
        "pairs": pairs,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({key: value for key, value in report.items() if key != "pairs"}, indent=2))


if __name__ == "__main__":
    main()
