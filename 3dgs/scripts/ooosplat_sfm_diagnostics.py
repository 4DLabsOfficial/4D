"""Read-only SfM geometry/coverage evidence; never filters or rejects cameras.

Statistics refer to the exact COLMAP model consumed by Brush, not the initial
500-view map. Large pose steps are observations, NOT proof of erroneous poses.
"""

from __future__ import annotations

import csv
import json
import math
import sqlite3
from contextlib import closing
from itertools import pairwise
from pathlib import Path

PROFILE = "read-only-final-sfm-v1"


def prepared_inventory(project: Path) -> list[str]:
    """Use the full job DB, not the undistorted registered-only training folder."""
    project = project.resolve(strict=True)
    database = project / "work/colmap/database.db"
    if not database.is_file() or not database.resolve().is_relative_to(project):
        raise ValueError(
            "diagnostic inventory requires this job's full prepared-frame database"
        )
    with closing(
        sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    ) as connection:
        names = sorted(
            name for (name,) in connection.execute("SELECT name FROM images")
        )
    if not names or len(names) != len(set(names)):
        raise ValueError("invalid full prepared-frame inventory")
    return names


def distribution(values) -> dict:
    samples = sorted(float(v) for v in values if math.isfinite(float(v)))
    if not samples:
        return {
            "count": 0,
            "mean": None,
            "p50": None,
            "p90": None,
            "p95": None,
            "max": None,
        }

    def quantile(fraction):
        index = (len(samples) - 1) * fraction
        low = int(index)
        high = min(low + 1, len(samples) - 1)
        return samples[low] + (samples[high] - samples[low]) * (index - low)

    return {
        "count": len(samples),
        "mean": sum(samples) / len(samples),
        "p50": quantile(0.5),
        "p90": quantile(0.9),
        "p95": quantile(0.95),
        "max": samples[-1],
    }


def coverage(names: list[str], registered: set[str]) -> dict:
    if len(names) != len(set(names)):
        raise ValueError("prepared frame inventory must have distinct names")
    if not registered <= set(names):
        raise ValueError("registered camera absent from prepared frame inventory")
    runs, start = [], None
    for index in range(len(names) + 1):
        missing = index < len(names) and names[index] not in registered
        if missing and start is None:
            start = index
        elif not missing and start is not None:
            runs.append(
                {
                    "start_index": start,
                    "end_index": index - 1,
                    "length": index - start,
                    "first_name": names[start],
                    "last_name": names[index - 1],
                }
            )
            start = None
    return {
        "prepared_images": len(names),
        "registered_images": len(registered),
        "registration_fraction": len(registered) / len(names) if names else None,
        "missing_images": len(names) - len(registered),
        "largest_missing_run": max((r["length"] for r in runs), default=0),
        "missing_runs": runs,
    }


def analyze(
    reconstruction, names: list[str], timestamps: dict[str, float], *, temporal: bool
) -> tuple[dict, list[dict]]:
    import numpy as np

    images = list(reconstruction.images.values())
    order = {name: i for i, name in enumerate(names)}
    registered = {image.name for image in images}
    covered = coverage(names, registered)
    rows, errors, centers, rotations = [], [], {}, {}
    track_edges = set()
    for image in sorted(images, key=lambda item: order[item.name]):
        camera = reconstruction.cameras[image.camera_id]
        pose = image.cam_from_world()
        matrix = np.asarray(pose.matrix())
        center = -matrix[:3, :3].T @ matrix[:3, 3]
        centers[image.image_id], rotations[image.image_id] = center, matrix[:3, :3]
        image_errors, depths = [], []
        observations = [point for point in image.points2D if point.has_point3D()]
        if observations:
            world_xyz = np.array(
                [
                    reconstruction.points3D[point.point3D_id].xyz
                    for point in observations
                ]
            )
            measured = np.array([point.xy for point in observations])
            camera_xyz = world_xyz @ matrix[:3, :3].T + matrix[:3, 3]
            depths = camera_xyz[:, 2].tolist()
            positive = camera_xyz[:, 2] > 0
            if positive.any():
                projected = camera.img_from_cam(camera_xyz[positive])
                residuals = np.linalg.norm(
                    np.asarray(projected) - measured[positive], axis=1
                )
                image_errors = residuals[np.isfinite(residuals)].tolist()
        errors.extend(image_errors)
        stats = distribution(image_errors)
        rows.append(
            {
                "name": image.name,
                "image_id": image.image_id,
                "camera_id": image.camera_id,
                "prepared_index": order[image.name],
                "timestamp_seconds": timestamps.get(image.name),
                "tracked_observations": len(depths),
                "behind_camera_observations": sum(d <= 0 for d in depths),
                "reprojection_p50_px": stats["p50"],
                "reprojection_p95_px": stats["p95"],
                "reprojection_max_px": stats["max"],
                "center_x": float(center[0]),
                "center_y": float(center[1]),
                "center_z": float(center[2]),
            }
        )
    # A star for each shared track is enough for connected components. Avoid
    # quadratic expansion of long tracks or treating unmatched images as linked.
    lengths = []
    for point in reconstruction.points3D.values():
        members = sorted(
            {
                element.image_id
                for element in point.track.elements
                if element.image_id in centers
            }
        )
        lengths.append(len(members))
        track_edges.update((members[0], member) for member in members[1:])
    parent = {i: i for i in centers}

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for first, second in track_edges:
        parent[find(second)] = find(first)
    components = {}
    for index in parent:
        components.setdefault(find(index), []).append(index)
    cameras = []
    for camera in reconstruction.cameras.values():
        params = [float(v) for v in camera.params]
        focal = [params[i] for i in camera.focal_length_idxs()]
        principal = [params[i] for i in camera.principal_point_idxs()]
        cameras.append(
            {
                "camera_id": camera.camera_id,
                "model": camera.model_name,
                "width": camera.width,
                "height": camera.height,
                "params": params,
                "focal_length_px": focal,
                "principal_point_px": principal,
                "focal_to_max_edge": [
                    v / max(camera.width, camera.height) for v in focal
                ],
                "finite_positive_focal": all(math.isfinite(v) and v > 0 for v in focal),
                "principal_point_inside_image": (
                    len(principal) == 2
                    and 0 <= principal[0] < camera.width
                    and 0 <= principal[1] < camera.height
                ),
            }
        )
    steps = []
    if temporal:
        for previous, current in pairwise(rows):
            a, b = previous["image_id"], current["image_id"]
            delta = rotations[b] @ rotations[a].T
            angle = math.degrees(
                math.acos(float(np.clip((np.trace(delta) - 1) / 2, -1, 1)))
            )
            seconds = current["timestamp_seconds"] - previous["timestamp_seconds"]
            distance = float(np.linalg.norm(centers[b] - centers[a]))
            steps.append(
                {
                    "from": previous["name"],
                    "to": current["name"],
                    "prepared_index_gap": current["prepared_index"]
                    - previous["prepared_index"],
                    "elapsed_video_seconds": seconds,
                    "translation_model_units": distance,
                    "translation_per_second_model_units": distance / seconds
                    if seconds > 0
                    else None,
                    "rotation_degrees": angle,
                }
            )
    summary = {
        "profile": PROFILE,
        "read_only": True,
        "camera_filtering_applied": False,
        "coverage": covered,
        "coverage_basis": "all prepared images in this job's full database, including Bridge; NOT filtered training folder",
        "reprojection_error_px": distribution(errors),
        "track_length": distribution(lengths),
        "cameras": cameras,
        "track_connected_component_sizes": sorted(
            (len(v) for v in components.values()), reverse=True
        ),
        "trajectory": {
            "temporal_order_known": temporal,
            "coordinate_units": "SfM arbitrary scale; NOT meters",
            "translation_steps": distribution(
                s["translation_model_units"] for s in steps
            ),
            "rotation_steps_degrees": distribution(
                s["rotation_degrees"] for s in steps
            ),
            "largest_translation_steps": sorted(
                steps, key=lambda s: s["translation_model_units"], reverse=True
            )[:20],
            "largest_rotation_steps": sorted(
                steps, key=lambda s: s["rotation_degrees"], reverse=True
            )[:20],
            "note": "Large steps/missing intervals are diagnostic candidates, not automatically bad poses.",
        },
        "note": "Fitted SfM observations, not held-out accuracy; no camera removal or quality gate.",
    }
    return summary, rows


def write_reports(
    reconstruction, names, timestamps, destination: Path, *, temporal: bool
) -> dict:
    summary, rows = analyze(reconstruction, names, timestamps, temporal=temporal)
    destination.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    )
    with destination.with_suffix(".csv").open("w", newline="") as output:
        if rows:
            writer = csv.DictWriter(output, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    return summary
