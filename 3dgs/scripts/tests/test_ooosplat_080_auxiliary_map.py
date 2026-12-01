import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

DIRECTORY = Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec = importlib.util.spec_from_file_location('auxiliary080',DIRECTORY/'auxiliary_feature_map.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_candidate_graph_retains_long_loops_and_does_not_compress_missing_frames():
    order = [str(i) for i in range(25)]
    pairs = module.candidate_pairs(order,{'0','1','20','24'},[('0','24')])
    assert ('0','24') in pairs
    assert ('0','1') in pairs
    assert ('20','24') in pairs
    assert ('1','20') not in pairs


def test_duplicate_source_identities_are_rejected():
    with pytest.raises(ValueError):
        module.candidate_pairs(['a','a'],{'a'},[])


def test_all_query_observations_excluded_from_auxiliary_map_pairs():
    reference,query = module.split_pairs([('a','b'),('a','c'),('c','d')],{'a','b'})
    assert reference == [('c','d')]
    assert query == [('a','c')]


def test_support_counts_distinct_features_and_landmarks_not_repeated_hypotheses():
    assert module.distinct_support([1,1,2,3],[5,6,5,7],[True]*4)==[0,3]


def test_query_reprojection_rejects_points_behind_camera():
    class Camera:
        def img_from_cam(self, xyz):
            return xyz[:,:2]/xyz[:,2:]
    result = module.reprojection_errors(np.array([[0.,0.],[0.,0.]]),
        np.array([[0.,0.,2.],[0.,0.,-2.]]),Camera(),np.eye(4))
    assert result[0] == 0 and np.isinf(result[1])


def test_upstream_triangulation_uses_geometric_verification_and_fixed_calibration(tmp_path):
    received = {}
    def main(*args,**kwargs):
        received.update(kwargs)
        return 'official'
    result = module.upstream_triangulation(SimpleNamespace(main=main),tmp_path/'new',
        'reference','images','pairs','features','matches')
    assert result=='official'
    assert received['skip_geometric_verification'] is False
    assert received['estimate_two_view_geometries'] is True
    assert received['mapper_options']['fix_existing_frames'] is True
    for name in ['focal_length','principal_point','extra_params','sensor_from_rig']:
        assert received['mapper_options']['ba_refine_'+name] is False


def test_never_let_upstream_delete_existing_auxiliary_database(tmp_path):
    called = []
    with pytest.raises(FileExistsError):
        module.upstream_triangulation(SimpleNamespace(main=lambda *a,**k:called.append(1)),
            tmp_path,'reference','images','pairs','features','matches')
    assert called==[]


def test_fixed_map_rejects_any_existing_camera_motion():
    class Camera:
        width,height,model,params = 640,360,'PINHOLE',np.array([500.,500.,320.,180.])
    class Image:
        name,camera_id = 'a',1
        def __init__(self,tx):
            self.pose = np.eye(4)[:3].copy()
            self.pose[0,3]=tx
        def cam_from_world(self):
            return SimpleNamespace(matrix=lambda:self.pose)
    before=SimpleNamespace(images={1:Image(0)},cameras={1:Camera()})
    same=SimpleNamespace(images={1:Image(0)},cameras={1:Camera()})
    assert module.fixed_model_audit(before,same)['max_pose_matrix_error']==0
    changed=SimpleNamespace(images={1:Image(.001)},cameras={1:Camera()})
    with pytest.raises(ValueError):
        module.fixed_model_audit(before,changed)
