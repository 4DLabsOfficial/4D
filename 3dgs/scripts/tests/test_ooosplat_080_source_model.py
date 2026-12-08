import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/"experiments/ooosplat080"
sys.path[:0]=[str(DIRECTORY),str(DIRECTORY.parents[1])]
spec=importlib.util.spec_from_file_location("source080",DIRECTORY/"source_model.py")
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def receipt(path):
    return {"source_hashes":{str(path/name):"sha" for name in module.REQUIRED_MODEL_FILES}}


def test_explicit_source_can_be_any_submodel_not_assumed_zero_or_one(tmp_path):
    path=tmp_path/"sparse-attempt-4/7"
    intent=receipt(path)
    intent["source_model"]=str(path)
    assert module.recorded_model(intent)==path


def test_legacy_single_hashed_map_is_compatible_without_rewriting_receipt(tmp_path):
    path=tmp_path/"model8"
    assert module.recorded_model(receipt(path))==path


def test_multiple_hashed_maps_require_explicit_identity_not_largest_or_first(tmp_path):
    a,b=receipt(tmp_path/"0"),receipt(tmp_path/"1")
    a["source_hashes"].update(b["source_hashes"])
    with pytest.raises(ValueError):
        module.recorded_model(a)


def test_explicit_unhashed_source_is_not_trusted(tmp_path):
    data=receipt(tmp_path/"1")
    data["source_model"]=str(tmp_path/"0")
    with pytest.raises(ValueError):
        module.recorded_model(data)


def test_database_can_be_explicit_and_does_not_need_a_special_filename(tmp_path):
    path=tmp_path/"input.sqlite"
    assert module.recorded_database({"source_database":str(path),"source_hashes":{str(path):"sha"}})==path
    with pytest.raises(ValueError):
        module.recorded_database({"source_database":str(path),"source_hashes":{}})


def geometry():
    poses={}
    for i,center in enumerate([[0,0,0],[2,0,0],[0,3,0],[0,0,1]]):
        pose=np.eye(4)
        pose[:3,3]=-np.array(center)
        poses[str(i)]=pose
    points={i:np.array([i,i*.3,2.]) for i in range(100)}
    return poses,points


def test_whole_map_identity_accepts_a_real_global_gauge_change():
    poses,points=geometry()
    rotation=np.array([[0.,-1,0],[1,0,0],[0,0,1]])
    shift=np.array([1.,2,3])
    target={}
    for name,pose in poses.items():
        center=-pose[:3,:3].T@pose[:3,3]
        matrix=np.eye(4)
        matrix[:3,:3]=pose[:3,:3]@rotation.T
        matrix[:3,3]=-matrix[:3,:3]@(2*rotation@center+shift)
        target[name]=matrix
    report=module.geometry_identity(poses,target,points,{i:2*rotation@p+shift for i,p in points.items()})
    assert report["all_points_checked"] and report["point_count"]==100 and abs(report["scale"]-2)<1e-12


def test_same_counts_and_names_do_not_hide_one_corrupt_point():
    poses,points=geometry()
    target={i:p.copy() for i,p in points.items()}
    target[99][0]+=1
    with pytest.raises(ValueError):
        module.geometry_identity(poses,poses,points,target)


def test_same_counts_with_different_image_identities_are_not_same_map():
    poses,points=geometry()
    target={"wrong-"+name:pose for name,pose in poses.items()}
    with pytest.raises(ValueError):
        module.geometry_identity(poses,target,points,points)
