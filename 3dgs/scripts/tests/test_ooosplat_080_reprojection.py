import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).parents[1] / 'experiments/ooosplat080'
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('reprojection_audit', ROOT / 'reprojection_audit.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Camera:
    def img_from_cam(self, points, check_cheirality):
        assert check_cheirality is False
        with np.errstate(invalid='ignore', divide='ignore'):
            return points[:, :2] / points[:, 2:3] * 100


def test_recompute_not_cached_error_and_preserve_depth():
    matrix = np.column_stack((np.eye(3), [0, 0, 1]))
    errors, z = module.projected_observations(Camera(), matrix,
        [[1, 0, 1], [1, 0, -3]], [[50, 0], [-53, 4]])
    assert np.allclose(errors, [0, 5])
    assert np.allclose(z, [2, -2])


def test_nonfinite_is_reported_not_silently_dropped():
    summary = module.distribution([0, 1, 12, float('inf'), float('nan')])
    assert summary['count'] == 5
    assert summary['nonfinite'] == 2
    assert summary['gt_10'] == 1
    assert summary['median'] == 1


def test_empty_is_unknown_not_zero_error():
    assert module.distribution([])['median'] is None


def test_corrupt_shape_rejected():
    with pytest.raises(ValueError):
        module.projected_observations(Camera(), np.eye(4), [[0, 0, 1]], [[0, 0]])


def test_real_binding_map_without_get_and_invalid_references():
    class BoundMap:
        def __init__(self):
            self.data = {7: SimpleNamespace(xyz=np.array([1, 0, 2]), error=1e150)}
        def __contains__(self, key):
            return key in self.data
        def __getitem__(self, key):
            return self.data[key]
        def __len__(self):
            return len(self.data)
        def values(self):
            return self.data.values()
    points = [SimpleNamespace(point3D_id=i, xy=np.array([50, 0]), has_point3D=lambda: True)
              for i in (7, 999)]
    image = SimpleNamespace(has_pose=True, points2D=points, name='a.jpg', image_id=1, camera_id=1,
        cam_from_world=lambda: SimpleNamespace(matrix=lambda: np.column_stack((np.eye(3), [0, 0, 0]))))
    model = SimpleNamespace(images={1: image}, cameras={1: Camera()}, points3D=BoundMap(), num_reg_images=lambda: 1)
    result = module.audit(model)
    assert result['actual_projection_px']['median'] == 0
    assert result['stored_point_error_px_not_recomputed']['max'] == 1e150
    assert result['missing_landmark_references'] == 1
