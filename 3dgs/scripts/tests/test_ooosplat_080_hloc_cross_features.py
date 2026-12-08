import importlib.util
from pathlib import Path
import sys

import numpy as np

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('hloc_cross080',DIRECTORY/'hloc_cross_feature_audit.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_klt_resize_centers_map_back_to_raw_corner_pixels_before_camera_unprojection():
    actual=module.tracked_raw_pixels(np.array([[0.,0.],[320.,180.]]),(1920,1080),(640,360))
    assert np.allclose(actual,[[1.5,1.5],[961.5,541.5]])


def test_every_large_regression_and_old_failure_is_included_not_only_successes():
    def row(i,before,after,count=30):
        return {'source_sequence_index':i,'before':{'count':count,'median_px':before},
                'after':{'count':count,'median_px':after}}
    values=[row(1,.1,300),row(2,30,.1),row(150,.1,.1),row(3,.1,.1),row(4,200,200,3)]
    assert [r['source_sequence_index'] for r in module.targets(values)]==[1,2,150]


def test_newly_registered_pairs_are_checked_even_if_the_old_map_had_no_pose():
    row={'source_sequence_index':7,'candidate_only_pair':True,
         'before':{'count':0,'median_px':None},'after':{'count':30,'median_px':.1}}
    assert module.targets([row])==[row]


def test_absent_detector_matches_remain_unknown_without_reading_wrong_feature_rows(monkeypatch):
    monkeypatch.setattr(module,'oriented_matches',lambda *args:None)
    def forbidden(*args):
        raise AssertionError('No detector pair: must not dereference feature IDs')
    aa,bb=module.verified_pixels(None,{'alias-a':1,'alias-b':2},forbidden,1,'a','b',{'a':'alias-a','b':'alias-b'})
    assert aa.shape==bb.shape==(0,2)
    assert module.summarize([])['median_px'] is None


def test_absent_detector_image_is_unknown_not_a_fabricated_pose():
    aa,bb=module.verified_pixels(None,{},None,0,'a','b',{})
    assert aa.shape==bb.shape==(0,2)
