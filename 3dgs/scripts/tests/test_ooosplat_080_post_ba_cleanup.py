import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).parents[1] / 'experiments/ooosplat080'
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('post_ba_cleanup', ROOT/'post_ba_cleanup.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_only_official_observation_filters_using_official_defaults():
    calls = []
    manager = SimpleNamespace(
        filter_observations_with_negative_depth=lambda: calls.append('negative') or 32,
        filter_all_points3D=lambda e, a: calls.append((e, a)) or 1200)
    native = SimpleNamespace(
        IncrementalPipelineOptions=lambda: SimpleNamespace(mapper=SimpleNamespace(
            filter_max_reproj_error=4., filter_min_tri_angle=1.5)),
        ObservationManager=lambda model: manager)
    receipt = module.official_filter(object(), native)
    assert calls == ['negative', (4., 1.5)]
    assert receipt['native_negative_depth_filter_return_value'] == 32


def test_filter_cannot_change_camera_identity_or_pose():
    before = ({'a': np.eye(4)}, {1: np.array([500., 300., 200.])})
    module.assert_camera_state(before, before)
    with pytest.raises(ValueError):
        module.assert_camera_state(before, ({'b': np.eye(4)}, before[1]))
    with pytest.raises(ValueError):
        module.assert_camera_state(before, (before[0], {1: np.array([501., 300., 200.])}))
