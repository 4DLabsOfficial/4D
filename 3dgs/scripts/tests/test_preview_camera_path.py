import sys
from pathlib import Path

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview_camera_path import sample_camera_path  # noqa: E402


def fixture():
    poses = np.repeat(np.eye(4)[None], 2, axis=0)
    poses[1, :3, :3] = Rotation.from_euler("z", 90, degrees=True).as_matrix()
    poses[1, 0, 3] = 10
    intrinsics = np.repeat(np.eye(3)[None], 2, axis=0)
    intrinsics[0, 0, 0] = 100
    intrinsics[1, 0, 0] = 200
    return poses, intrinsics


def test_interpolates_full_video_timeline_without_repeated_observed_views():
    poses, intrinsics = fixture()
    outputs, Ks, provenance = sample_camera_path(
        [0.0, 2.0], poses, intrinsics,
        np.array([0.0, 0.5, 1.0, 1.5, 2.0]),
    )
    assert np.allclose(outputs[:, 0, 3], [0, 2.5, 5, 7.5, 10])
    assert np.allclose(Ks[:, 0, 0], [100, 125, 150, 175, 200])
    assert np.allclose(
        Rotation.from_matrix(outputs[2, :3, :3]).as_euler("xyz", degrees=True),
        [0, 0, 45], atol=1e-5,
    )
    assert [p["pose_kind"] for p in provenance] == [
        "observed", "interpolated", "interpolated", "interpolated", "observed",
    ]


def test_unobserved_dataset_ends_are_explicitly_clamped():
    poses, intrinsics = fixture()
    outputs, _, provenance = sample_camera_path(
        [1.0, 3.0], poses, intrinsics, np.array([0.0, 1.0, 2.0, 3.0, 4.0]),
    )
    assert np.allclose(outputs[:, 0, 3], [0, 0, 5, 10, 10])
    assert [p["pose_kind"] for p in provenance] == [
        "boundary_clamped", "observed", "interpolated", "observed", "boundary_clamped",
    ]


def test_duplicate_or_disordered_observations_rejected():
    poses, intrinsics = fixture()
    with pytest.raises(ValueError, match="non-chronological"):
        sample_camera_path([1, 1], poses, intrinsics, np.array([1.0]))
