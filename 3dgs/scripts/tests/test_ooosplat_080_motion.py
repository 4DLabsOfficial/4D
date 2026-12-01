import importlib.util
from pathlib import Path

import numpy as np
import pytest

PATH = Path(__file__).parents[1] / "experiments/ooosplat080/motion_audit.py"
spec = importlib.util.spec_from_file_location("motion080", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_missing_frame_is_never_treated_as_an_adjacent_observation():
    views = [{"name": name, "timestamp": i} for i, name in enumerate(["a", "c", "d"])]
    assert [(a["name"], b["name"]) for a, b in module.adjacent_pairs(["a", "b", "c", "d"], views)] == [("c", "d")]


@pytest.mark.parametrize("names,views", [(["a","a"], []), (["a"], [{"name":"b"}]),
    (["a","b"], [{"name":"a"},{"name":"a"}])])
def test_corrupt_or_incomplete_inventory_is_not_silently_reinterpreted(names, views):
    with pytest.raises(ValueError):
        list(module.adjacent_pairs(names, views))


def test_nonincreasing_timestamps_are_not_normal_motion():
    with pytest.raises(ValueError):
        list(module.adjacent_pairs(["a", "b"], [{"name":"a","timestamp":2},{"name":"b","timestamp":1}]))


def test_translated_pinhole_consistent_epipolar_observations():
    first = np.array([[.1, .2], [.3, .5]])
    second = first + np.array([-0.1, 0])
    a, b = np.eye(4), np.eye(4)
    b[0,3] = -1
    assert np.allclose(module.epipolar_errors(first, second, np.eye(3), np.eye(3), a, b), 0)
    second[:,1] += 10
    assert np.allclose(module.epipolar_errors(first, second, np.eye(3), np.eye(3), a, b), 10/np.sqrt(2))


def test_zero_baseline_is_unknown_not_perfect_zero_error():
    points=np.array([[0.,0.]])
    assert module.epipolar_errors(points, points + 100, np.eye(3), np.eye(3), np.eye(4), np.eye(4)) is None


@pytest.mark.parametrize("count", [0,1,2,3])
def test_textureless_plane_never_crashes_homography(count):
    assert module.fit_plane(np.zeros((count,2)), np.zeros((count,2))) == (None,None)


def test_nonfinite_geometry_is_not_reported_as_low_error():
    with pytest.raises(ValueError):
        module.epipolar_errors(np.array([[np.nan,0]]), np.zeros((1,2)), np.eye(3),np.eye(3),np.eye(4),np.eye(4))


def test_missing_residual_samples_are_not_zero_success():
    assert module.summarize(None) == {"count":0,"median_px":None,"p95_px":None}
    assert module.summarize([np.nan]) == {"count":0,"median_px":None,"p95_px":None}
