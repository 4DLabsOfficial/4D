import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('hloc_training080',DIRECTORY/'hloc_training_benchmark.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_pair_new_calibration_and_images_with_official_undistortion(tmp_path):
    arguments=module.undistort_arguments('colmap','raw-images','new-model',tmp_path/'new')
    assert arguments[:2]==['colmap','image_undistorter']
    assert arguments[arguments.index('--image_path')+1]=='raw-images'
    assert arguments[arguments.index('--input_path')+1]=='new-model'
    assert arguments[arguments.index('--max_image_size')+1]=='1920'
    assert '--camera_params' not in arguments
    with pytest.raises(FileExistsError):
        module.undistort_arguments('colmap','raw','map',tmp_path)


def test_independent_geometry_receipt_must_match_every_actual_model_file(tmp_path):
    model=tmp_path/'model'
    model.mkdir()
    for name in ('images.bin','cameras.bin','points3D.bin'):
        (model/name).write_bytes(b'geometry')
    path=model/'images.bin'
    evidence={'new_model':str(model),'maps_unchanged':True,'source_images_and_database_unchanged':True,
              'model_hashes':{str(p.resolve()):module.digest(p) for p in model.glob('*.bin')}}
    assert module.checked_evidence(evidence,model)==evidence['model_hashes']
    path.write_bytes(b'different')
    with pytest.raises(ValueError):
        module.checked_evidence(evidence,model)


def test_official_undistortion_may_change_pixels_but_not_world_geometry():
    def image(tx):
        matrix=np.eye(4)[:3].copy()
        matrix[0,3]=tx
        return SimpleNamespace(name='a',cam_from_world=lambda:SimpleNamespace(matrix=lambda:matrix))
    raw=SimpleNamespace(images={1:image(0)},points3D={1:SimpleNamespace(xyz=np.array([1.,2.,3.]))})
    paired=SimpleNamespace(images={1:image(0)},points3D=raw.points3D,
        cameras={1:SimpleNamespace(model_name='PINHOLE',params=np.array([500.,500.,320.,180.]))})
    assert module.paired_geometry_audit(raw,paired)['max_pose_matrix_error']==0
    paired.images={1:image(.01)}
    with pytest.raises(ValueError):
        module.paired_geometry_audit(raw,paired)


def test_original_native_brush_argv_preserves_spaces_and_ignores_runtime_output(tmp_path):
    path=tmp_path/'brush.log'
    path.write_text('executable: /runtime/brush_app\narguments:\n  --total-train-iters\n  15000\n  /my data/scene\n[runtime] not another argument\n')
    assert module.original_brush_arguments(path)==['--total-train-iters','15000','/my data/scene']


def test_missing_native_argument_header_is_not_guessed(tmp_path):
    path=tmp_path/'brush.log'
    path.write_text('executable: /runtime/brush_app\nmissing argv\n')
    with pytest.raises(ValueError):
        module.original_brush_arguments(path)


def test_arbitrary_production_or_unbound_source_not_allowed():
    assert not module.allowed_control_source(Path('/data1/3dgs/3dgs_app/jobs/not-a-job'),{})
    assert not module.allowed_control_source(Path('/data1/3dgs/3dgs_app/jobs'+'/'+'a'*32),{})
    assert not module.allowed_control_source(Path('/tmp/random'),{})
