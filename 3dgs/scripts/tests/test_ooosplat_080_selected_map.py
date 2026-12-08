import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace as NS

import pytest

DIRECTORY = Path(__file__).parents[1] / 'experiments/ooosplat080'
sys.path.insert(0, str(DIRECTORY))
spec = importlib.util.spec_from_file_location('selectedmap080', DIRECTORY/'select_consistent_map.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
spec2 = importlib.util.spec_from_file_location('selectedrunner080', DIRECTORY/'refinement_benchmark.py')
runner = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(runner)


def test_exact_binary_selection_does_not_remove_any_camera():
    assert module.checked_labels({'a':0, 'b':1}, ['a','b'], {'a':False,'b':True}) == 1


@pytest.mark.parametrize('labels,changed', [({'a':0},{'a':False,'b':True}),
    ({'a':0,'b':2},{'a':False,'b':True}), ({'a':0,'b':True},{'a':False,'b':True}),
    ({'a':0,'b':1},{'a':False,'b':False})])
def test_unsupported_states_missing_frames_and_invented_estimates_are_rejected(labels, changed):
    with pytest.raises(ValueError):
        module.checked_labels(labels, ['a','b'], changed)


def test_original_runner_still_relocalizes_by_default_without_selection(tmp_path):
    args = NS(pose_selection=None, source_model=tmp_path/'raw')
    phase, command = runner.pose_preparation(args, tmp_path/'project', tmp_path/'source', tmp_path/'output', '/pycolmap')
    assert phase == 'relocalization' and '--control-model' in command
    assert str(tmp_path/'raw') in command


def test_selected_runner_imports_only_explicit_selection_not_new_pnp_or_frames(tmp_path):
    args = NS(pose_selection=tmp_path/'selection.json', source_model=tmp_path/'raw')
    phase, command = runner.pose_preparation(args, tmp_path/'project', tmp_path/'source', tmp_path/'output', '/pycolmap')
    assert phase == 'pose_selection_import'
    assert command[1].endswith('select_consistent_map.py')
    assert command[2:] == [str(tmp_path/'selection.json'), str(tmp_path/'source'), str(tmp_path/'raw'), str(tmp_path/'output')]
