import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/"experiments/ooosplat080"
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location("review080",DIRECTORY/"review_refinement.py")
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_gauge_camera_transform_preserves_the_projection_of_a_scaled_rotated_world():
    matrix=np.eye(4)
    matrix[:3,3]=[.1,.2,.3]
    rotation=np.array([[0.,-1,0],[1,0,0],[0,0,1]])
    shift=np.array([2.,3,4])
    point=np.array([1.,2,5])
    result=module.transform_camera(matrix,2,rotation,shift)
    a=matrix[:3,:3]@point+matrix[:3,3]
    b=result[:3,:3]@(2*rotation@point+shift)+result[:3,3]
    assert np.allclose(a[:2]/a[2],b[:2]/b[2])


def test_review_covers_ends_and_all_large_updates_not_only_favorable_samples():
    views=[{'name':str(i),'timestamp':float(i)} for i in range(100)]
    changes=[{'name':str(i),'rotation_change_degrees':10} for i in range(10,30)]
    chosen=module.choose_views(views,changes,{},samples=4)
    names={v['name'] for v,_ in chosen}
    assert {'0','99'}<=names
    assert {str(i) for i in range(10,30)}<=names
    assert len(names)>20


def test_visual_review_cannot_compute_on_a_different_visible_device():
    module.validate_visible_gpu(2,{'CUDA_VISIBLE_DEVICES':'2'})
    for env in [{},{'CUDA_VISIBLE_DEVICES':'0'},{'CUDA_VISIBLE_DEVICES':'6,7'}]:
        with pytest.raises(ValueError):
            module.validate_visible_gpu(2,env)
