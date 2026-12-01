import importlib.util
import json
from pathlib import Path
import sys
import subprocess

import pytest

SCRIPTS=Path(__file__).parents[1]
sys.path.insert(0,str(SCRIPTS))
spec=importlib.util.spec_from_file_location('plain_cache_activation',SCRIPTS/'ooosplat_plain_cache.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def fixture(tmp_path):
    project=tmp_path/'project';colmap=project/'work/colmap';root=colmap/'splatcapture-plain-sfm'
    (root/'recapture-model').mkdir(parents=True)
    (colmap/'sparse/0').mkdir(parents=True)
    for name in ['cameras.bin','images.bin','points3D.bin']:
        (root/'recapture-model'/name).write_bytes(b'coherent SIFT cache')
        (colmap/'sparse/0'/name).write_bytes(b'trained SP result')
    (colmap/'database.db').write_bytes(b'original SIFT DB')
    (root/'recapture.db').write_bytes(b'calibrated SIFT DB')
    (project/'final.ply').write_bytes(b'trusted trained PLY')
    receipt={'status':'complete','database_path':str(colmap/'database.db'),
        'recapture_cache':{'database':str(root/'recapture.db'),'model':str(root/'recapture-model'),
            'audit':{'all_seed_image_ids_names_cameras_and_feature_rows_verified':True}}}
    (root/'receipt.json').write_text(json.dumps(receipt))
    return project,root


def test_cache_finalize_keeps_trained_sp_model_ply_and_original_db(tmp_path):
    project,root=fixture(tmp_path)
    result=module.finalize(project)
    assert result['training_features']=='superpoint' and result['recapture_features']=='sift'
    assert (project/'final.ply').read_bytes()==b'trusted trained PLY'
    assert (root/'training-sparse/0/images.bin').read_bytes()==b'trained SP result'
    assert (root/'original-native-sift.db').read_bytes()==b'original SIFT DB'
    assert (project/'work/colmap/database.db').read_bytes()==b'calibrated SIFT DB'
    assert (project/'work/colmap/sparse/0/images.bin').read_bytes()==b'coherent SIFT cache'
    assert json.loads((root/'receipt.json').read_text())['cache_activated']
    with pytest.raises(ValueError):module.finalize(project)


def test_cache_without_real_feature_axis_validation_is_not_activated(tmp_path):
    project,root=fixture(tmp_path)
    p=root/'receipt.json';r=json.loads(p.read_text());r['recapture_cache']['audit']['all_seed_image_ids_names_cameras_and_feature_rows_verified']=False
    p.write_text(json.dumps(r))
    with pytest.raises(ValueError):module.finalize(project)
    assert (project/'work/colmap/database.db').read_bytes()==b'original SIFT DB'
    assert (project/'work/colmap/sparse/0/images.bin').read_bytes()==b'trained SP result'


def test_cache_cannot_claim_another_project_database(tmp_path):
    project,root=fixture(tmp_path);p=root/'receipt.json';r=json.loads(p.read_text());r['database_path']=str(tmp_path/'other.db');p.write_text(json.dumps(r))
    with pytest.raises(ValueError):module.finalize(project)


def test_tiny_one_level_map_keeps_upstream_backend_gates_not_forced_gpu():
    spec=importlib.util.spec_from_file_location('plain_cache_worker',SCRIPTS/'ooosplat_plain_sfm_worker.py')
    worker=importlib.util.module_from_spec(spec);spec.loader.exec_module(worker)
    original={'caspar':{'minimumKeypoints':2000000,'minimumVerifiedMatches':2000000},
              'shared':{'bridgeTriggerRatio':0},'brushProfiles':{'balanced':{'maxSplats':1000000}}}
    learned,small=worker.ba_configurations(original)
    assert small==original
    assert learned['caspar']=={'minimumKeypoints':1000000,'minimumVerifiedMatches':2000000}
    assert original['caspar']['minimumKeypoints']==2000000


def test_pipeline_cache_activation_does_not_require_training_python_packages():
    subprocess.run([sys.executable,'-S','-c',
        'import sys;sys.path.insert(0,'+repr(str(SCRIPTS))+');import ooosplat_plain_cache;'
        'assert "numpy" not in sys.modules;assert "torch" not in sys.modules'],check=True)
