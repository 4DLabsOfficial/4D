#!/usr/bin/env python3
"""Compare an estimated camera trajectory with a COLMAP reference via Sim(3).

The candidate may be another COLMAP reconstruction or the JSON report emitted
by ``run_mast3r_sfm.py``.  Camera centres and orientations are matched by image
basename before a single Umeyama similarity transform is fitted.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np


@dataclass(frozen=True)
class CameraPose:
    center: np.ndarray
    camera_to_world: np.ndarray


def load_colmap(path: Path) -> dict[str, CameraPose]:
    try:
        import pycolmap
    except ImportError as exc:
        raise SystemExit("pycolmap is required to read COLMAP reconstructions") from exc

    reconstruction = pycolmap.Reconstruction(path)
    result: dict[str, CameraPose] = {}
    for image_id in reconstruction.reg_image_ids():
        image = reconstruction.image(image_id)
        world_to_camera = image.cam_from_world()
        result[Path(image.name).name] = CameraPose(
            center=np.asarray(world_to_camera.inverse().translation, dtype=np.float64),
            camera_to_world=np.asarray(world_to_camera.rotation.matrix(), dtype=np.float64).T,
        )
    return result


def load_json(path: Path) -> dict[str, CameraPose]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    result: dict[str, CameraPose] = {}
    for camera in payload["cameras"]:
        matrix = np.asarray(camera["camera_to_world"], dtype=np.float64)
        if matrix.shape not in {(4, 4), (3, 4)}:
            raise ValueError(f"invalid camera_to_world shape for {camera['name']}: {matrix.shape}")
        result[Path(camera["name"]).name] = CameraPose(
            center=matrix[:3, 3],
            camera_to_world=matrix[:3, :3],
        )
    return result


def fit_similarity(source: np.ndarray, target: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    """Return scale, rotation and translation mapping source onto target."""

    if source.shape != target.shape or source.ndim != 2 or source.shape[1] != 3:
        raise ValueError("source and target must both have shape (N, 3)")
    if source.shape[0] < 3:
        raise ValueError("at least three common cameras are required")

    source_mean = source.mean(axis=0)
    target_mean = target.mean(axis=0)
    source_centered = source - source_mean
    target_centered = target - target_mean
    covariance = target_centered.T @ source_centered / source.shape[0]
    left, singular_values, right_transpose = np.linalg.svd(covariance)
    signs = np.ones(3)
    if np.linalg.det(left @ right_transpose) < 0:
        signs[-1] = -1
    rotation = left @ np.diag(signs) @ right_transpose
    source_variance = np.mean(np.sum(source_centered**2, axis=1))
    if source_variance <= np.finfo(np.float64).eps:
        raise ValueError("candidate camera centres have zero spatial variance")
    scale = float(np.sum(singular_values * signs) / source_variance)
    translation = target_mean - scale * (rotation @ source_mean)
    return scale, rotation, translation


def percentile(values: np.ndarray, fraction: float) -> float:
    return float(np.percentile(values, fraction))


def rotation_errors_degrees(
    candidate_rotations: np.ndarray,
    reference_rotations: np.ndarray,
    alignment_rotation: np.ndarray,
) -> np.ndarray:
    aligned = np.einsum("ij,njk->nik", alignment_rotation, candidate_rotations)
    relative = np.einsum("nij,njk->nik", np.transpose(reference_rotations, (0, 2, 1)), aligned)
    cosines = np.clip((np.trace(relative, axis1=1, axis2=2) - 1.0) / 2.0, -1.0, 1.0)
    return np.degrees(np.arccos(cosines))


def trajectory_diameter(points: np.ndarray) -> float:
    differences = points[:, None, :] - points[None, :, :]
    return float(np.sqrt(np.max(np.sum(differences**2, axis=2))))


def compare(reference: dict[str, CameraPose], candidate: dict[str, CameraPose]) -> dict[str, Any]:
    names = sorted(reference.keys() & candidate.keys())
    if len(names) < 3:
        raise ValueError(f"only {len(names)} common camera names")

    reference_centres = np.stack([reference[name].center for name in names])
    candidate_centres = np.stack([candidate[name].center for name in names])
    scale, rotation, translation = fit_similarity(candidate_centres, reference_centres)
    aligned_centres = scale * np.einsum("ij,nj->ni", rotation, candidate_centres) + translation
    centre_errors = np.linalg.norm(aligned_centres - reference_centres, axis=1)
    diameter = trajectory_diameter(reference_centres)

    reference_rotations = np.stack([reference[name].camera_to_world for name in names])
    candidate_rotations = np.stack([candidate[name].camera_to_world for name in names])
    rotation_errors = rotation_errors_degrees(candidate_rotations, reference_rotations, rotation)

    return {
        "common_cameras": len(names),
        "reference_cameras": len(reference),
        "candidate_cameras": len(candidate),
        "similarity": {
            "scale": scale,
            "rotation": rotation.tolist(),
            "translation": translation.tolist(),
        },
        "reference_trajectory_diameter": diameter,
        "center_error": {
            "rmse": float(np.sqrt(np.mean(centre_errors**2))),
            "normalized_rmse": (
                float(np.sqrt(np.mean(centre_errors**2)) / diameter) if diameter > 0 else None
            ),
            "median": float(np.median(centre_errors)),
            "p90": percentile(centre_errors, 90),
            "max": float(np.max(centre_errors)),
        },
        "rotation_error_degrees": {
            "mean": float(np.mean(rotation_errors)),
            "median": float(np.median(rotation_errors)),
            "p90": percentile(rotation_errors, 90),
            "max": float(np.max(rotation_errors)),
        },
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference-colmap", type=Path, required=True)
    candidate = parser.add_mutually_exclusive_group(required=True)
    candidate.add_argument("--candidate-colmap", type=Path)
    candidate.add_argument("--candidate-json", type=Path)
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    reference = load_colmap(args.reference_colmap)
    candidate = (
        load_colmap(args.candidate_colmap)
        if args.candidate_colmap is not None
        else load_json(args.candidate_json)
    )
    payload = {
        "reference": str(args.reference_colmap.resolve()),
        "candidate": str((args.candidate_colmap or args.candidate_json).resolve()),
        **compare(reference, candidate),
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
