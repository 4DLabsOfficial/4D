import importlib.util
from pathlib import Path
import sys
import subprocess

import pytest

DIRECTORY=Path(__file__).parents[1]/"experiments/ooosplat080"
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location("benchmark080",DIRECTORY/"refinement_benchmark.py")
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def arguments():
    return ['--total-train-iters','15000','--max-resolution','1920','--max-splats','1000000',
        '--growth-select-fraction','.12','--export-path','/old/results','--export-name','final.ply.tmp','/old/dataset']


def test_training_changes_paths_not_algorithm_or_budget():
    source=arguments()
    result=module.brush_arguments(source,Path('/old/dataset'),Path('/new/dataset'),Path('/new/results'))
    assert source==arguments()
    assert result[:8]==source[:8]
    assert result[-1]=='/new/dataset'
    assert result[result.index('--export-path')+1]=='/new/results'


def test_controller_can_start_without_numpy_or_any_site_packages():
    result=subprocess.run([sys.executable,'-S',str(DIRECTORY/'refinement_benchmark.py'),'--help'],
        capture_output=True,text=True,check=True)
    assert '--source-model' in result.stdout and '--runtime-repo' in result.stdout
    assert 'Traceback' not in result.stderr


def test_unknown_training_budget_is_not_silently_normalized():
    args=arguments()
    args[args.index('--max-splats')+1]='4000000'
    with pytest.raises(ValueError):
        module.brush_arguments(args,Path('/old/dataset'),Path('/new/dataset'),Path('/new/results'))


def test_duplicate_source_dataset_is_not_rewritten_ambiguously():
    with pytest.raises(ValueError):
        module.brush_arguments(arguments()+['/old/dataset'],Path('/old/dataset'),Path('/new/dataset'),Path('/new/results'))


def test_child_does_not_receive_proxy_secrets_or_old_cuda_visibility(monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY','http://proxy.invalid')
    monkeypatch.setenv('THIRD_PARTY_API_TOKEN','private')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','6,7')
    monkeypatch.setenv('LD_PRELOAD','/unrelated/library.so')
    env=module.child_environment(Path('/runtime'),Path('/case'),3,'nerfstudio080')
    assert env['CUDA_VISIBLE_DEVICES']=='3' and env['GPU']=='3'
    assert not {'HTTPS_PROXY','THIRD_PARTY_API_TOKEN','LD_PRELOAD'}&set(env)


def test_collected_transient_source_handle_is_not_falsely_treated_as_current_success():
    assert module.validate_source_state({'LoadState':'not-found','MainPID':'0','ActiveState':'inactive','Result':'success'}) == \
        'collected_handle_requires_persisted_artifact_verification'
    assert module.validate_source_state({'LoadState':'loaded','MainPID':'0','ActiveState':'inactive','Result':'success'}) == \
        'loaded_successful_terminal_handle'


@pytest.mark.parametrize('fields',[
    {'LoadState':'loaded','MainPID':'10','ActiveState':'active','Result':'success'},
    {'LoadState':'loaded','MainPID':'0','ActiveState':'failed','Result':'exit-code'},
    {'MainPID':'0','ActiveState':'inactive','Result':'success'}])
def test_running_failed_or_unknown_source_is_never_a_completed_control(fields):
    with pytest.raises(ValueError):
        module.validate_source_state(fields)


@pytest.mark.parametrize('gpu',[0,5,6,7])
def test_forbidden_or_reserved_gpu_never_reaches_locking_or_compute(gpu):
    with pytest.raises(ValueError):
        with module.lease(gpu):
            pytest.fail('Reserved GPU was leased')
