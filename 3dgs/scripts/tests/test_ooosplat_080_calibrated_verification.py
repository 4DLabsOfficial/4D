import importlib.util
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest
import numpy as np

ROOT=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(ROOT))
spec=importlib.util.spec_from_file_location('calibrated_verification',ROOT/'calibrated_verification.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_options_match_pinned_hloc_not_tighter_geometry_gates():
    assert module.verification_options()=={'ransac':{'max_num_trials':20000,'min_inlier_ratio':.1}}


def test_native_profile_does_not_silently_use_hloc_looser_ransac_parameters():
    assert module.verification_options(profile='native')=={}
    assert module.verification_options(random_seed=42,profile='native')=={'ransac':{'random_seed':42}}
    assert module.verification_options(True,42,'native')=={'use_degensac':True,'ransac':{'random_seed':42}}
    with pytest.raises(ValueError):
        module.verification_options(profile='invented')


def test_controlled_degensac_only_changes_official_switch_and_shared_seed():
    a=module.verification_options(False,42);b=module.verification_options(True,42)
    assert a['ransac']==b['ransac']
    assert {**a,'use_degensac':True}==b


def test_track_graph_hash_ignores_inlier_row_order_not_real_track_changes():
    data=np.array([[1,3],[4,2]],dtype='<u4')
    row=(123,2,2,2,data.tobytes())
    reverse=(123,2,2,2,data[::-1].tobytes())
    assert module.accepted_graph_fingerprint([row])==module.accepted_graph_fingerprint([reverse])
    assert module.accepted_graph_fingerprint([row])!=module.accepted_graph_fingerprint([(124,*row[1:])])


def test_cannot_modify_a_source_or_production_database(tmp_path):
    with pytest.raises(ValueError):
        module.reverify_calibrated_matches(tmp_path/'source.db',tmp_path,object())


def test_prior_must_be_real_before_verification(tmp_path,monkeypatch):
    monkeypatch.setattr(module,'EXPERIMENTS',tmp_path)
    root=tmp_path/'new-attempt';root.mkdir()
    dbpath=root/'database.db'
    with sqlite3.connect(dbpath) as db:
        db.execute('CREATE TABLE cameras(camera_id INTEGER,prior_focal_length INTEGER)')
        db.execute('INSERT INTO cameras VALUES (1,0)')
    with pytest.raises(ValueError,match='real shared calibration'):
        module.reverify_calibrated_matches(dbpath,root,object())


def test_raw_matches_and_feature_rows_preserved(tmp_path,monkeypatch):
    monkeypatch.setattr(module,'EXPERIMENTS',tmp_path)
    root=tmp_path/'new-attempt';root.mkdir()
    dbpath=root/'database.db'
    with sqlite3.connect(dbpath) as db:
        db.execute('CREATE TABLE cameras(camera_id INTEGER,prior_focal_length INTEGER)')
        db.execute('INSERT INTO cameras VALUES (1,1)')
        db.execute('CREATE TABLE images(image_id INTEGER,name TEXT)')
        db.executemany('INSERT INTO images VALUES (?,?)',[(1,'a.jpg'),(2,'b.jpg')])
        db.execute('CREATE TABLE matches(pair_id INTEGER,rows INTEGER)')
        db.execute('INSERT INTO matches VALUES (?,10)',(2147483649,))
        db.execute('CREATE TABLE two_view_geometries(pair_id INTEGER PRIMARY KEY,config INTEGER,rows INTEGER,cols INTEGER,data BLOB)')
        db.execute('INSERT INTO two_view_geometries VALUES (2147483649,3,7,2,?)',(np.zeros((7,2),dtype='<u4').tobytes(),))
    def verify(database,pairs_path,options):
        assert pairs_path.read_text()=='a.jpg b.jpg\n'
        assert options==module.verification_options()
        with sqlite3.connect(database) as db:
            assert db.execute('SELECT count(*) FROM two_view_geometries').fetchone()==(0,)
            db.execute('INSERT INTO two_view_geometries VALUES (2147483649,2,8,2,?)',(np.zeros((8,2),dtype='<u4').tobytes(),))
    receipt=module.reverify_calibrated_matches(dbpath,root,SimpleNamespace(verify_matches=verify))
    assert receipt['all_other_database_tables_unchanged']
    assert receipt['raw_pairs']==1
    with pytest.raises(FileExistsError):
        module.reverify_calibrated_matches(dbpath,root,SimpleNamespace(verify_matches=verify))
