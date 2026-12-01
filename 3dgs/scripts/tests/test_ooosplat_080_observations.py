import importlib.util
from pathlib import Path
import sys

import numpy as np

DIRECTORY = Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('observation080',DIRECTORY/'observation_audit.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_native_corner_origin_sift_does_not_get_another_half_pixel_shift():
    class Camera:
        def cam_from_img(self,xy):
            return (xy-[100.,50.])/200
    k=np.array([[400.,0,200.],[0,400.,100.],[0,0,1.]])
    xy=np.array([[100.,50.],[140.,70.]])
    expected=xy*2*np.array([.3,.4])
    assert np.allclose(module.corner_points_from_raw(Camera(),xy,k,[.3,.4]),expected)


def test_target_selection_keeps_all_previous_outliers_not_only_improvements():
    order=[str(i) for i in range(1200)]
    rows=[{'first':'10','second':'11','before':20.,'after_ba':.1},
          {'first':'30','second':'31','before':.1,'after_ba':20.}]
    targets=module.target_pairs(rows,set(order),order)
    assert ('10','11') in targets and ('30','31') in targets
    assert ('0','1') in targets and ('1050','1051') in targets
    assert ('170','171') in targets


def test_probe_never_invents_a_pose_for_an_unregistered_image():
    order=[str(i) for i in range(1200)]
    targets=module.target_pairs([],set(order)-{'171'},order)
    assert ('170','171') not in targets
