import copy
from contextlib import closing
import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

CODE=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(CODE))
import plain_performance as performance


def test_backend_gate_change_does_not_change_geometry_or_training_recipe():
    original={'caspar':{'minimumKeypoints':2000000,'minimumVerifiedMatches':2000000},
              'shared':{'bridgeTriggerRatio':0},'brushProfiles':{'balanced':{'maxSplats':1000000}}}
    before=copy.deepcopy(original)
    selected=performance.main_gpu_configuration(original)
    assert original==before
    assert selected['caspar']=={'minimumKeypoints':1,'minimumVerifiedMatches':1}
    assert {k:v for k,v in selected.items() if k!='caspar'}=={k:v for k,v in original.items() if k!='caspar'}


def test_main_thread_bounds_are_opt_in_and_do_not_change_candidates(monkeypatch):
    spec=importlib.util.spec_from_file_location('private_main_map',Path(__file__).parents[1]/'ooosplat_main_map.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    monkeypatch.delenv(performance.VARIABLE,raising=False)
    old=module.commands(Path('colmap'),Path('db'),Path('images'),Path('model'),'images',1)
    monkeypatch.setenv(performance.VARIABLE,performance.PROFILE)
    new=module.commands(Path('colmap'),Path('db'),Path('images'),Path('model'),'images',1)
    assert new==[old[0]+['--FeatureMatching.num_threads','32'],old[1]+['--Mapper.num_threads','16']]


def test_unknown_performance_profile_fails_closed(monkeypatch):
    monkeypatch.setenv(performance.VARIABLE,'typo')
    with pytest.raises(ValueError):performance.enabled()


def test_actual_ba_worker_command_threads_match_preflight_without_mutating_recipe(monkeypatch):
    command=['colmap','point_triangulator','--Mapper.num_threads','8']
    monkeypatch.delenv(performance.VARIABLE,raising=False)
    assert performance.bound_mapper_threads(command)==command
    monkeypatch.setenv(performance.VARIABLE,performance.PROFILE)
    assert performance.bound_mapper_threads(command)==command[:-1]+['16']
    assert command[-1]=='8'


def database(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript('CREATE TABLE cameras(camera_id INTEGER PRIMARY KEY,model INTEGER,width INTEGER,height INTEGER,params BLOB,prior_focal_length INTEGER);'
                         'CREATE TABLE images(image_id INTEGER PRIMARY KEY,name TEXT);'
                         'CREATE TABLE matches(pair_id INTEGER PRIMARY KEY,rows INTEGER,cols INTEGER,data BLOB);'
                         'CREATE TABLE two_view_geometries(pair_id INTEGER PRIMARY KEY,config INTEGER,rows INTEGER,cols INTEGER,data BLOB);')
        db.execute('INSERT INTO cameras VALUES(1,2,100,80,?,0)',(np.array([50.,50.,40.,0.],dtype='<f8').tobytes(),))
        db.execute('INSERT INTO images VALUES(1,"sp_frame.jpg")')
    return path


def test_no_python_connection_crosses_native_boundaries(tmp_path, monkeypatch):
    path = database(tmp_path / "database.db")
    connect = sqlite3.connect
    held = []

    def track(*args, **kwargs):
        held.append(connect(*args, **kwargs))
        return held[-1]

    def require_closed():
        for db in held:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                db.execute("SELECT 1")

    def native(*args, **kwargs):
        assert held
        require_closed()
        with closing(connect(path)) as db:
            assert db.execute("SELECT prior_focal_length FROM cameras").fetchone() == (1,)

    monkeypatch.setattr(sqlite3, "connect", track)
    camera = SimpleNamespace(camera_id=1, model=2, width=100, height=80, params=[73., 50., 40., 0.])
    receipt = performance.verify_once(path, tmp_path/"pairs", camera, tmp_path, SimpleNamespace(verify_matches=native))
    require_closed()
    performance.reuse_verified(path, receipt, 42)
    require_closed()
    with closing(connect(path)) as db, db:
        db.execute("INSERT INTO two_view_geometries VALUES (1, 2, 0, 2, NULL)")
        db.execute("UPDATE cameras SET prior_focal_length=0")
    with pytest.raises(ValueError, match="unverified"):
        performance.verify_once(path, tmp_path/"pairs", camera, tmp_path, SimpleNamespace(verify_matches=native))
    require_closed()
    with closing(connect(path)) as db:
        assert db.execute("SELECT prior_focal_length FROM cameras").fetchone() == (0,)


def test_single_pass_uses_real_calibration_before_only_official_call(tmp_path):
    path=database(tmp_path/'database.db'); calls=[]
    camera=SimpleNamespace(camera_id=1,model=2,width=100,height=80,params=[73.,50.,40.,0.])
    def verify(dbpath,pairs,options):
        calls.append(options)
        with sqlite3.connect(dbpath) as db:
            params,prior=db.execute('SELECT params,prior_focal_length FROM cameras').fetchone()
            assert prior==1 and np.frombuffer(params,dtype='<f8')[0]==73.
            db.execute('INSERT INTO two_view_geometries VALUES(123,2,1,2,?)',(np.array([[1,2]],dtype='<u4').tobytes(),))
    receipt=performance.verify_once(path,tmp_path/'pairs.txt',camera,tmp_path,SimpleNamespace(verify_matches=verify))
    assert calls==[{'ransac':{'max_num_trials':20000,'min_inlier_ratio':.1,'random_seed':42}}]
    with sqlite3.connect(path) as db:db.execute('UPDATE images SET name="frame.jpg"')
    reused=performance.reuse_verified(path,receipt,42)
    assert reused['reused_same_fresh_run_verification'] and reused['seconds']==0
    with sqlite3.connect(path) as db:db.execute('UPDATE cameras SET prior_focal_length=0')
    with pytest.raises(ValueError,match='changed'):performance.reuse_verified(path,receipt,42)


def test_single_pass_rejects_different_seed_or_verifier(tmp_path):
    path=database(tmp_path/'db');camera=SimpleNamespace(camera_id=1,model=2,width=100,height=80,params=[73.,50.,40.,0.])
    receipt=performance.verify_once(path,tmp_path/'pairs',camera,tmp_path,SimpleNamespace(verify_matches=lambda *a,**k:None))
    for seed,degensac in [(41,False),(42,True)]:
        with pytest.raises(ValueError):performance.reuse_verified(path,receipt,seed,degensac)
