import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace as NS

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/"experiments/ooosplat080"
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location("refine080",DIRECTORY/"refine_relocalized.py")
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_triangulation_is_fixed_pose_and_calibration_not_another_unbounded_mapper():
    options=module.triangulation_options(NS(mapper=NS()),[1,2])
    assert options.fix_existing_frames and options.mapper.fix_existing_frames
    assert options.constant_cameras==options.mapper.constant_cameras=={1,2}
    assert options.ba_global_function_tolerance==1e-6
    assert not options.ba_refine_focal_length and not options.ba_refine_principal_point
    assert not options.ba_refine_extra_params and not options.ba_refine_sensor_from_rig


def test_joint_ba_only_requests_the_current_visible_gpu():
    options=module.ba_options(NS(ceres=NS(solver_options=NS())))
    assert options.ceres.gpu_index=="0" and options.ceres.use_gpu
    assert options.ceres.solver_options.num_threads==8
    assert not options.refine_focal_length and not options.refine_extra_params


def camera(params):
    return NS(cameras={1:NS(model_name="SIMPLE_RADIAL",width=1920,height=1080,params=np.array(params))})


def test_fixed_calibration_rejects_silent_focal_or_distortion_changes():
    module.assert_intrinsics_same(camera([1600,960,540,.01]),camera([1600,960,540,.01]))
    with pytest.raises(ValueError):
        module.assert_intrinsics_same(camera([1600,960,540,.01]),camera([1601,960,540,.01]))
    with pytest.raises(ValueError):
        module.assert_intrinsics_same(camera([1600,960,540,.01]),camera([1600,960,540,.02]))
