import importlib.util
from pathlib import Path
import sys

import numpy as np

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('learned080',DIRECTORY/'learned_observation_audit.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_learned_pixel_center_shift_happens_before_downsampling():
    view={'width':1909,'height':1073,'K':[[1669.,0,954.5],[0,1669.,536.5],[0,0,1.]]}
    pixels,k=module.analysis_pixels(np.array([[0.,0.],[954.,536.]]),view)
    scales=np.array([640/1909,360/1073])
    assert np.allclose(pixels,[[.5*scales[0],.5*scales[1]],[320.,180.]])
    assert np.allclose(k[:2,2],[320.,180.])


def test_third_feature_audit_uses_estimated_poses_not_a_new_fitted_f_as_truth():
    k=np.array([[500.,0,320.],[0,500.,180.],[0,0,1.]])
    a,b=np.eye(4),np.eye(4)
    b[0,3]=-1
    va={'width':640,'height':360,'K':k.tolist(),'w2c':a.tolist()}
    vb={**va,'w2c':b.tolist()}
    pair={'first':va,'second':vb,'after_first':va,'after_second':vb}
    first=np.array([[10.,10.],[30.,20.],[50.,30.]])
    second=first+[-5.,0.]
    result=module.evidence(first,second,pair)
    assert result['before']['median_px']==0
    second[:,1]+=10
    result=module.evidence(first,second,pair)
    assert result['before']['median_px']>5


def test_featureless_probe_is_unknown_not_perfect_compatibility():
    a,b=np.eye(4),np.eye(4)
    b[0,3]=-1
    va={'width':640,'height':360,'K':np.eye(3).tolist(),'w2c':a.tolist()}
    vb={**va,'w2c':b.tolist()}
    report=module.evidence(np.empty((0,2)),np.empty((0,2)),{'first':va,'second':vb,'after_first':va,'after_second':vb})
    assert report['before']['count']==0 and report['before']['median_px'] is None


def test_portrait_video_contact_sheet_does_not_crop_the_bottom_of_the_frame(tmp_path):
    from PIL import Image
    image_path=tmp_path/'portrait.jpg'
    Image.new('RGB',(240,640),'blue').save(image_path)
    a,b=np.eye(4),np.eye(4)
    b[0,3]=-1
    va={'path':str(image_path),'width':240,'height':640,'K':np.eye(3).tolist(),'w2c':a.tolist(),'timestamp':0.}
    vb={**va,'w2c':b.tolist()}
    pair={'first':va,'second':vb,'after_first':va,'after_second':vb}
    destination=tmp_path/'contact.jpg'
    module.visual_pair(destination,pair,np.empty((0,2)),np.empty((0,2)))
    with Image.open(destination) as image:
        assert image.size==(1280,1340)
        assert image.getpixel((120,1330))[2]>240


def test_undefined_epipolar_observation_is_not_counted_as_an_error(monkeypatch):
    monkeypatch.setattr(module,'epipolar_errors',lambda *args:np.array([0.,np.nan]))
    view={'width':640,'height':360,'K':np.eye(3).tolist(),'w2c':np.eye(4).tolist()}
    report=module.evidence(np.zeros((2,2)),np.zeros((2,2)),
        {'first':view,'second':view,'after_first':view,'after_second':view})
    assert report['before']['count']==1
    assert report['before']['fraction_within_2_analysis_px']==1.
