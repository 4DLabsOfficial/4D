import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(ROOT))
spec=importlib.util.spec_from_file_location('frozen_map_localization',ROOT/'frozen_map_localization.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def test_queries_cannot_feed_each_other_or_replace_reference_landmarks():
    result=module.query_neighbors(['a','q1','q2','b'],{'a','b'},
        [('a','q1'),('q1','q2'),('q2','b'),('a','b')])
    assert result=={'q1':{'a'},'q2':{'b'}}


def test_all_loop_references_retained_no_temporal_distance_cutoff():
    order=[str(i) for i in range(1200)]
    result=module.query_neighbors(order,{'0','1199'},[('0','1'),('1199','1')])
    assert result['1']=={'0','1199'}


def test_pose_limits_are_native_not_new_quality_gates():
    fake=SimpleNamespace(IncrementalPipelineOptions=lambda:SimpleNamespace(get_mapper=lambda:
        SimpleNamespace(abs_pose_max_error=12,abs_pose_min_num_inliers=30,abs_pose_min_inlier_ratio=.25)))
    assert module.native_pose_limits(fake)=={'max_error':12,'min_inliers':30,'min_ratio':.25}
    with pytest.raises(ValueError):module.query_neighbors(['a','a'],{'a'},[])
