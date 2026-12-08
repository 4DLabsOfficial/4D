"""Only explicit private treatment changes local backend, never baseline quality."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]/'scripts'))


def test_default_policy_stays_cpu_local_and_gpu_global():
    from ooosplat_060_ba import arguments
    actual=arguments(['/colmap','mapper'],{'gpu_index':0})
    assert actual==['/colmap','mapper','--Mapper.ba_local_backend','CERES',
                    '--Mapper.ba_global_backend','CASPAR','--Mapper.ba_gpu_index','0','--log_level','2']


@pytest.mark.parametrize('command',['mapper','point_triangulator','image_registrator'])
def test_treatment_changes_only_local_backend(command):
    from ooosplat_060_ba import arguments,LOCAL_GPU_PROFILE
    original=['/colmap',command,'--Mapper.ba_local_num_images','6',
              '--Mapper.ba_global_function_tolerance','0.000001',
              '--Mapper.ba_local_max_num_iterations','25']
    control=arguments(original,{'gpu_index':0})
    treatment=arguments(original,{'gpu_index':0},local=LOCAL_GPU_PROFILE)
    changed=[(a,b) for a,b in zip(control,treatment) if a!=b]
    assert len(control)==len(treatment) and changed==[('CERES','CASPAR')]


def test_final_global_backend_does_not_change():
    from ooosplat_060_ba import arguments,LOCAL_GPU_PROFILE
    args=['/colmap','bundle_adjuster','--BundleAdjustmentCeres.function_tolerance','0']
    assert arguments(args,{'gpu_index':0})==arguments(args,{'gpu_index':0},local=LOCAL_GPU_PROFILE)


def test_profile_requires_explicit_known_opt_in_and_pinned_backend():
    from ooosplat_060_ba import local_profile,LOCAL_GPU_PROFILE
    assert local_profile({}) is None
    assert local_profile({'OOOSPLAT_COLMAP_BACKEND':'ooosplat-060','OOOSPLAT_LOCAL_BA_PROFILE':LOCAL_GPU_PROFILE})==LOCAL_GPU_PROFILE
    for env in [{'OOOSPLAT_LOCAL_BA_PROFILE':LOCAL_GPU_PROFILE},
                {'OOOSPLAT_COLMAP_BACKEND':'ooosplat-060','OOOSPLAT_LOCAL_BA_PROFILE':'typo'}]:
        with pytest.raises(ValueError):local_profile(env)


def test_treatment_cannot_silently_become_cpu():
    from ooosplat_060_ba import arguments,LOCAL_GPU_PROFILE
    with pytest.raises(RuntimeError,match='GPU execution probe'):
        arguments(['/colmap','mapper'],{'gpu_index':None},local=LOCAL_GPU_PROFILE)


def test_local_gpu_probe_does_not_override_small_global_cpu_gate():
    from ooosplat_060_ba import arguments,LOCAL_GPU_PROFILE
    argv=arguments(['/colmap','mapper'],{'gpu_index':None,'local_gpu_index':0},local=LOCAL_GPU_PROFILE)
    assert argv[argv.index('--Mapper.ba_local_backend')+1]=='CASPAR'
    assert argv[argv.index('--Mapper.ba_global_backend')+1]=='CERES'
    assert argv[argv.index('--Mapper.ba_gpu_index')+1]=='0'
    # A standalone global adjustment has no local BA to probe/force.
    assert arguments(['/colmap','bundle_adjuster'],{'gpu_index':None},local=LOCAL_GPU_PROFILE)==[
        '/colmap','bundle_adjuster','--BundleAdjustment.backend','CERES']


def test_geometric_probe_does_not_fabricate_detector_descriptors():
    source=Path(__file__).resolve().parents[3]/'scripts/experiments/local_gpu_ba/benchmark.py'
    text=source.read_text()
    assert 'db.write_matches' in text and 'db.write_keypoints' in text
    assert 'db.write_descriptors' not in text
    assert "root=BASE/'probe-v2'" in text


@pytest.mark.parametrize('command', [
    'feature_extractor', 'sequential_matcher', 'exhaustive_matcher',
    'matches_importer', 'mapper', 'bundle_adjuster',
])
@pytest.mark.parametrize('query', ['-h', '--help', '--version'])
def test_real_engine_dispatch_keeps_health_queries_out_of_gpu_ba(monkeypatch, command, query):
    """Native health calls the wrapper, not just the BA argument helper."""
    import sys
    import ooosplat_engine as engine
    import ooosplat_060_ba as ba

    monkeypatch.setattr(sys, 'argv', ['colmap', command, query])
    monkeypatch.setattr(engine, 'engine_environment', lambda gpu: {
        'GPU': str(gpu), 'OOOSPLAT_COLMAP_BACKEND': 'ooosplat-060',
        'OOOSPLAT_LOCAL_BA_PROFILE': 'caspar-local-v1',
    })
    monkeypatch.setattr(engine, 'colmap_configuration', lambda env: {
        'backend': 'ooosplat-060', 'binary': '/verified/colmap', 'library_path': '/verified/lib',
    })
    monkeypatch.setattr(engine, 'verify_colmap', lambda config: config)
    monkeypatch.setattr(ba, 'run', lambda *a, **k: pytest.fail('help must not execute a GPU BA'))
    calls = []

    class NativeDispatch(Exception):
        pass

    def execute(binary, argv, environment):
        calls.append((binary, argv, environment))
        raise NativeDispatch()

    monkeypatch.setattr(engine.os, 'execve', execute)
    with pytest.raises(NativeDispatch):
        engine.main()
    assert len(calls) == 1
    assert calls[0][0] == '/verified/colmap'
    assert calls[0][1] == ['/verified/colmap', command, query]


def test_failed_local_gpu_preserves_attempt_and_never_retries_cpu(tmp_path,monkeypatch):
    import ooosplat_060_ba as ba
    for key,value in {'OOOSPLAT_COLMAP_BACKEND':'ooosplat-060',
                      'OOOSPLAT_LOCAL_BA_PROFILE':ba.LOCAL_GPU_PROFILE,
                      'GPU':'2','CUDA_VISIBLE_DEVICES':'2'}.items():monkeypatch.setenv(key,value)
    monkeypatch.setattr(ba,'configuration',lambda _: {'binary':'/colmap','library_path':'/lib'})
    monkeypatch.setattr(ba.subprocess,'check_output',lambda *a,**k:'{"gpu_index":0,"detail":"probe passed"}')
    ba.DISABLED.clear();db=tmp_path/'database.db';db.touch();out=tmp_path/'model';out.mkdir();calls=[]
    def execute(argv,**kwargs):
        calls.append(argv);(out/'partial.bin').write_bytes(b'preserve failed attempt')
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(ba.subprocess,'run',execute)
    with pytest.raises(ba.subprocess.CalledProcessError):
        ba.run(['/colmap','mapper','--output_path',str(out)],db)
    audit=json.loads((tmp_path/'splatcapture-ba-060.json').read_text())[0]
    assert len(calls)==1 and not audit['retried_ceres'] and audit['local_cpu_fallback_forbidden']
    assert (out/'partial.bin').read_bytes()==b'preserve failed attempt'
    assert calls[0][calls[0].index('--Mapper.ba_local_backend')+1]=='CASPAR'
