"""Sample a continuous camera path from registered input observations.

Intermediate poses are interpolated, not estimated from unregistered frames.
The caller must retain this provenance in the preview metadata.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.spatial.transform import Rotation, Slerp


def sample_camera_path(
    observed_times: list[float],
    observed_poses: np.ndarray,
    observed_intrinsics: np.ndarray,
    target_times: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, list[dict]]:
    """Interpolate translation/rotation/intrinsics; clamp unobserved ends."""
    times = np.asarray(observed_times, dtype=np.float64)
    targets = np.asarray(target_times, dtype=np.float64)
    poses = np.asarray(observed_poses, dtype=np.float64)
    intrinsics = np.asarray(observed_intrinsics, dtype=np.float64)
    if (len(times) < 2 or poses.shape != (len(times), 4, 4)
            or intrinsics.shape != (len(times), 3, 3)
            or targets.ndim != 1 or not np.all(np.isfinite(times))
            or not np.all(np.isfinite(targets)) or not np.all(np.isfinite(poses))
            or not np.all(np.isfinite(intrinsics)) or not np.all(np.diff(times) > 0)):
        raise ValueError("invalid or non-chronological camera path")
    if len(targets) == 0 or not np.all(np.diff(targets) >= 0):
        raise ValueError("target times must be nonempty and chronological")
    # WorldMirror/COLMAP stores rigid camera-to-world poses. Slerp avoids the
    # non-rigid rotations produced by interpolating matrix entries directly.
    rotation = Slerp(times, Rotation.from_matrix(poses[:, :3, :3]))
    clipped = np.clip(targets, times[0], times[-1])
    output_poses = np.broadcast_to(np.eye(4), (len(targets), 4, 4)).copy()
    output_poses[:, :3, :3] = rotation(clipped).as_matrix()
    for axis in range(3):
        output_poses[:, axis, 3] = np.interp(
            clipped, times, poses[:, axis, 3]
        )
    left = np.clip(np.searchsorted(times, clipped, side="right") - 1, 0, len(times) - 1)
    right = np.clip(left + 1, 0, len(times) - 1)
    fraction = np.divide(
        clipped - times[left], times[right] - times[left],
        out=np.zeros_like(clipped), where=right != left,
    )
    output_intrinsics = ((1 - fraction[:, None, None]) * intrinsics[left]
                         + fraction[:, None, None] * intrinsics[right])
    provenance = []
    for target, lo, hi, alpha in zip(targets, left, right, fraction):
        if target < times[0] or target > times[-1]:
            kind = "boundary_clamped"
        elif math.isclose(target, times[lo], abs_tol=1e-8):
            kind = "observed"
        elif math.isclose(target, times[hi], abs_tol=1e-8):
            kind = "observed"
        else:
            kind = "interpolated"
        provenance.append({
            "pose_kind": kind,
            "left_observation": int(lo),
            "right_observation": int(hi),
            "interpolation_fraction": round(float(alpha), 6),
        })
    return output_poses, output_intrinsics, provenance
