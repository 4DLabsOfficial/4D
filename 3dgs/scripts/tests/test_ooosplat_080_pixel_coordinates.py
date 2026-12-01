import importlib.util
from pathlib import Path

import numpy as np
import pytest

MODULE_PATH = Path(__file__).parents[1] / 'experiments/ooosplat080/motion_audit.py'
spec = importlib.util.spec_from_file_location('pixels080', MODULE_PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_opencv_pixel_centers_become_colmap_corner_coordinates():
    points = np.array([[0., 0.], [9.3, 7.6]])
    result = module.opencv_to_colmap(points)
    assert np.array_equal(result, [[.5, .5], [9.8, 8.1]])
    assert np.array_equal(points, [[0., 0.], [9.3, 7.6]])


@pytest.mark.parametrize('points', [np.zeros(2), np.zeros((3, 3)), [[np.nan, 0]], [[0, np.inf]]])
def test_invalid_observations_are_not_coerced_to_success(points):
    with pytest.raises(ValueError):
        module.opencv_to_colmap(points)


def test_fractional_resize_preserves_the_actual_pixel_rays():
    width, height = 1909, 1073
    k = np.array([[1669., 0, 954.5], [0, 1669., 536.5], [0, 0, 1.]])
    image = np.zeros((height, width), np.uint8)
    resized, output_k = module.resize_for_colmap(image, {'width': width, 'height': height, 'K': k})
    assert resized.shape == (360, 640)
    assert np.array_equal(k, [[1669., 0, 954.5], [0, 1669., 536.5], [0, 0, 1.]])
    original_cv = np.array([[0., 0.], [1777.25, 913.75], [954., 536.]])
    scales = np.array([640 / width, 360 / height])
    # OpenCV's explicit-dsize pixel center mapping, not simple x*scale.
    output_cv = (original_cv + .5) * scales - .5
    first = np.c_[module.opencv_to_colmap(original_cv), np.ones(3)] @ np.linalg.inv(k).T
    second = np.c_[module.opencv_to_colmap(output_cv), np.ones(3)] @ np.linalg.inv(output_k).T
    assert np.allclose(first, second, atol=1e-14, rtol=0)


def test_no_resize_does_not_change_calibration():
    k = np.array([[70., 0, 50.], [0, 70., 25.], [0, 0, 1.]])
    image = np.zeros((50, 100), np.uint8)
    output, output_k = module.resize_for_colmap(image, {'width': 100, 'height': 50, 'K': k})
    assert output.shape == image.shape and np.array_equal(output_k, k)


def test_shift_is_geometrically_necessary_for_a_rotated_pair():
    angle = .2
    a, b = np.eye(4), np.eye(4)
    b[:3, :3] = [[np.cos(angle), 0, np.sin(angle)], [0, 1, 0], [-np.sin(angle), 0, np.cos(angle)]]
    b[:3, 3] = [.2, .1, .05]
    k = np.array([[500., 0, 320.], [0, 500., 180.], [0, 0, 1.]])
    rng = np.random.default_rng(42)
    xyz = rng.uniform([-1, -1, 3], [1, 1, 8], (200, 3))
    def project(pose):
        projected = (xyz @ pose[:3, :3].T + pose[:3, 3]) @ k.T
        return projected[:, :2] / projected[:, 2:] - .5
    first, second = project(a), project(b)
    correct = module.epipolar_errors(module.opencv_to_colmap(first), module.opencv_to_colmap(second), k, k, a, b)
    incorrect = module.epipolar_errors(first, second, k, k, a, b)
    assert np.max(correct) < 1e-10
    assert np.median(incorrect) > .001


def test_image_camera_dimension_mismatch_is_not_silently_rescaled():
    with pytest.raises(ValueError):
        module.resize_for_colmap(np.zeros((20, 30), np.uint8), {'width': 30, 'height': 21, 'K': np.eye(3)})
