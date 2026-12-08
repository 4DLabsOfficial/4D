import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('trained_review080',DIRECTORY/'review_trained_map.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_actual_own_camera_center_and_local_right_shift_do_not_mutate_source():
    matrix=np.eye(4);matrix[:3,3]=[1,2,3]
    original=matrix.copy()
    view={'w2c':matrix.tolist()}
    assert np.allclose(module.center(view),[-1,-2,-3])
    shifted=module.lateral_camera(matrix,.25)
    assert np.allclose(module.center({'w2c':shifted.tolist()}),[-.75,-2,-3])
    assert np.array_equal(matrix,original)


def test_review_keeps_whole_video_and_every_large_conflict_including_newly_registered():
    views=[{'name':str(i),'timestamp':float(i)} for i in range(100)]
    evidence={'pairs':[{'first':'10','second':'11','after':{'count':30,'median_px':40}}],
        'candidate_only_pairs':[{'first':'33','second':'34','after':{'count':30,'median_px':40}}]}
    chosen=module.select_views(views,evidence,samples=2)
    assert {v['name'] for v,_ in chosen}=={'0','10','11','33','34','99'}


def test_actual_pycolmap_dictionary_result_does_not_get_confused_with_a_transform():
    transform=SimpleNamespace(scale=2.)
    assert module.sim3_result({'tgt_from_src':transform,'num_inliers':20}) is transform
    assert module.sim3_result(transform) is transform
    for value in (None,{'unrelated':transform},SimpleNamespace(scale=float('nan')),SimpleNamespace(scale=-1)):
        with pytest.raises(ValueError):
            module.sim3_result(value)


def test_pycolmap_array_scale_is_validated_and_converted_before_json_serialization():
    transform=SimpleNamespace(scale=np.array([2.]))
    assert json.loads(json.dumps({'scale':module.scale_value(transform)}))=={'scale':2.}
    for bad in (np.array([]),np.array([1.,2.]),np.array([float('inf')])):
        with pytest.raises(ValueError):
            module.scale_value(SimpleNamespace(scale=bad))
