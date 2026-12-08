import importlib.util
from pathlib import Path
import sys

import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('production_control080',DIRECTORY/'production_control_benchmark.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_exact_decoded_ordinals_not_lexicographic_or_fps_guesses():
    assert module.canonical_inventory(['frame_0000000090.jpg','frame_0000000002.jpg'],[2,90])=={
        'frame_0000000090.jpg':90,'frame_0000000002.jpg':2}


@pytest.mark.parametrize('names,selected',[
    (['frame_0000000001.jpg'],[0]),(['frame_0000000001.jpg']*2,[1]),(['other.jpg'],[0]),
])
def test_reject_wrong_or_duplicate_rgb_binding(names,selected):
    with pytest.raises(ValueError):module.canonical_inventory(names,selected)


def test_variable_rate_timeline_uses_real_pts_and_full_duration():
    stamps,duration=module.timeline({'a':0,'b':2},[
        {'best_effort_timestamp_time':'10.0'}, {'best_effort_timestamp_time':'10.03'},
        {'best_effort_timestamp_time':'10.2','duration_time':'0.05'}])
    assert stamps==pytest.approx({'a':0.,'b':.2})
    assert duration==pytest.approx(.25)


def test_decreasing_pts_rejected():
    with pytest.raises(ValueError):module.timeline({'a':0},[
        {'best_effort_timestamp_time':'1'}, {'best_effort_timestamp_time':'0'}])


def test_fresh_preparation_boundary_must_not_intercept_native_health_help():
    spec=importlib.util.spec_from_file_location('cold_prepare',DIRECTORY/'cold_video_prepare.py')
    cold=importlib.util.module_from_spec(spec);spec.loader.exec_module(cold)
    for args in [[],['mapper','-h'],['mapper','--help'],['mapper','--version'],
                 ['mapper','--input_path','checkpoint'],['point_triangulator','--input_path','map']]:
        assert not cold.is_preparation_boundary(args)
    assert cold.is_preparation_boundary(['mapper','--database_path','new.db','--output_path','new-map'])
