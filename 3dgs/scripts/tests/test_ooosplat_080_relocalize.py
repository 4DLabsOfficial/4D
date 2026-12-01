import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/"experiments/ooosplat080"
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location("relocalize080",DIRECTORY/"relocalize_map.py")
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_pair_decoder_never_reverses_the_query_and_reference():
    assert module.decode_pair(2*module.MAX_IMAGE_ID+11)==(2,11)
    with pytest.raises(ValueError):
        module.decode_pair(11*module.MAX_IMAGE_ID+2)


def test_equal_support_keeps_existing_pose():
    assert module.accepted_candidate(np.ones(30),[{"support":np.ones(30)}],30,.25) is None


def test_more_support_below_native_absolute_pose_minimum_is_not_a_repair():
    assert module.accepted_candidate(np.zeros(100),[{"support":np.r_[np.ones(29),np.zeros(71)]}],30,.25) is None
    assert module.accepted_candidate(np.zeros(200),[{"support":np.r_[np.ones(30),np.zeros(170)]}],30,.25) is None


def test_comparable_native_threshold_candidate_can_improve_existing_pose():
    candidate={"support":np.r_[np.ones(50),np.zeros(50)]}
    assert module.accepted_candidate(np.r_[np.ones(30),np.zeros(70)],[candidate],30,.25) is candidate


def test_different_candidate_pools_cannot_fake_improvement():
    with pytest.raises(ValueError):
        module.accepted_candidate(np.zeros(30),[{"support":np.ones(60)}],30,.25)


def test_projection_uses_world_to_camera_and_drops_behind_camera():
    class Camera:
        def img_from_cam(self,xyz):
            return np.divide(xyz[:,:2],xyz[:,2:],out=np.full((len(xyz),2),np.nan),where=xyz[:,2:]>0)
    matrix=np.eye(4)[:3]
    matrix[0,3]=2
    assert module.support(Camera(),matrix,[[0,0,2],[0,0,-2]],[[1,0],[-1,0]],12).tolist()==[True,False]
