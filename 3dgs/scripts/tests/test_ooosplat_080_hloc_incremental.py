import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('hloc_incremental080',DIRECTORY/'hloc_incremental.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_official_reconstruction_starts_without_old_geometry_and_keeps_shared_camera(tmp_path):
    received={}
    def main(*args,**kwargs):
        received.update(kwargs)
        return 'model'
    assert module.upstream_reconstruction(SimpleNamespace(main=main),
        SimpleNamespace(CameraMode=SimpleNamespace(SINGLE='single')),
        tmp_path/'new','images','pairs','features','matches',['a','b'])=='model'
    assert received['camera_mode']=='single'
    assert received['image_options']=={'camera_model':'SIMPLE_RADIAL'}
    assert received['image_list']==['a','b']
    assert received['skip_geometric_verification'] is False
    assert 'input_path' not in received
    assert received['mapper_options']['ba_global_function_tolerance']==1e-6
    assert received['mapper_options']['random_seed']==42
    assert 'fix_existing_frames' not in received['mapper_options']


def test_cold_hloc_never_deletes_old_database(tmp_path):
    with pytest.raises(FileExistsError):
        module.upstream_reconstruction(None,None,tmp_path,'images','pairs','features','matches',['a'])
