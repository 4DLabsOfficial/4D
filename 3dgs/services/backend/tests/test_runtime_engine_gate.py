import importlib.util
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def engine(monkeypatch):
    scripts = Path(__file__).parents[3] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('runtime_engine_gate_test', scripts/'ooosplat_engine.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('argv0', ['colmap', '/some/job/engines/linux/colmap/bin/colmap'])
def test_parent_reenters_real_script_not_a_bare_or_deleted_argv0(tmp_path, monkeypatch, engine, argv0):
    monkeypatch.setattr(sys, 'argv', [argv0, 'feature_extractor', '--database_path', 'own.db'])
    monkeypatch.setenv('SPLAT_RUNTIME_RESOURCE_ROOT', str(tmp_path))
    monkeypatch.setenv('SPLAT_RUNTIME_SFM_SLOTS', '1')
    monkeypatch.delenv('SPLAT_RUNTIME_RESOURCE_OWNED', raising=False)
    calls=[]
    monkeypatch.setattr(engine.subprocess, 'run',
                        lambda command, **kw: (calls.append((command,kw)),SimpleNamespace(returncode=0))[1])
    with pytest.raises(SystemExit) as exit:
        engine.main()
    assert exit.value.code == 0
    command,kw = calls[0]
    assert Path(command[1]).is_file()
    assert command[2:] == ['--runtime-resource-child','feature_extractor','--database_path','own.db']
    assert kw['env']['SPLAT_RUNTIME_RESOURCE_OWNED'] == 'sfm'


def test_child_preserves_native_dispatch_without_another_slot(monkeypatch, engine):
    monkeypatch.setattr(sys, 'argv', ['ooosplat_engine.py','--runtime-resource-child','mapper','--help'])
    monkeypatch.setenv('SPLAT_RUNTIME_RESOURCE_OWNED', 'sfm')
    calls=[];monkeypatch.setattr(engine,'run_engine',lambda: calls.append(sys.argv.copy()))
    engine.main()
    assert calls == [['colmap','mapper','--help']]


def test_unowned_resource_child_cannot_bypass_admission(monkeypatch, engine):
    monkeypatch.setattr(sys,'argv',['ooosplat_engine.py','--runtime-resource-child','mapper'])
    monkeypatch.delenv('SPLAT_RUNTIME_RESOURCE_OWNED',raising=False)
    with pytest.raises(ValueError,match='owning'):engine.main()


@pytest.mark.parametrize('count',[90,250,251,500,501])
@pytest.mark.parametrize('kind',['images','video'])
def test_only_sp_continuation_skips_whole_stage_cpu_reservation(tmp_path, monkeypatch, engine,count,kind):
    database=tmp_path/'new.db'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE images (image_id INTEGER)')
        db.executemany('INSERT INTO images VALUES (?)',[(i,) for i in range(count)])
    monkeypatch.setattr(sys,'argv',['colmap','mapper','--database_path',str(database)])
    monkeypatch.setenv('SPLAT_RUNTIME_RESOURCE_ROOT',str(tmp_path))
    monkeypatch.setenv('SPLAT_RUNTIME_SFM_SLOTS','1')
    monkeypatch.setenv('OOOSPLAT_PLAIN_SFM_PROFILE','plain-seeded-superpoint-lightglue-v1')
    monkeypatch.setenv('OOOSPLAT_PLAIN_INPUT_KIND',kind)
    monkeypatch.setenv('OOOSPLAT_PLAIN_SELECTED_PHOTOS','1')
    calls=[]
    monkeypatch.setattr(engine,'run_engine',lambda: calls.append(True))
    def child(command,**kwargs):
        assert command[2:]==['--runtime-resource-child','mapper','--database_path',str(database)]
        assert kwargs['env']['SPLAT_RUNTIME_RESOURCE_OWNED']=='sfm'
        calls.append('admitted')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(engine.subprocess,'run',child)
    if count<=250:
        with pytest.raises(SystemExit) as exit:engine.main()
        assert exit.value.code==0 and calls==['admitted']
    else:
        engine.main()
        assert calls==[True]
    assert not list(tmp_path.glob('sfm/*.ticket'))


@pytest.mark.parametrize('command,flag',[
    ('feature_extractor','--FeatureExtraction.num_threads'),
    ('exhaustive_matcher','--FeatureMatching.num_threads'),
    ('mapper','--Mapper.num_threads'),
    ('point_triangulator','--Mapper.num_threads'),
])
def test_explicit_cpu_budget_does_not_change_reconstruction_parameters(engine,command,flag):
    args=[command,flag+'=64','--database_path','own.db','--Mapper.random_seed','42']
    actual=engine.runtime_cpu_arguments(args,{'SPLAT_RUNTIME_SFM_THREADS':'12'})
    assert actual[-2:]==[flag,'12']
    assert '--Mapper.random_seed' in actual and '42' in actual
    assert not any(x.endswith('=64') for x in actual)
    assert engine.runtime_cpu_arguments(args,{})==args
    help_args=[command,'-h']
    assert engine.runtime_cpu_arguments(help_args,{'SPLAT_RUNTIME_SFM_THREADS':'12'})==help_args
