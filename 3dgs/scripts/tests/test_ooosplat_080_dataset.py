import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/"experiments/ooosplat080"
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location("dataset080",DIRECTORY/"training_dataset.py")
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Pinhole:
    def __init__(self,focal,center):
        self.focal,self.center=focal,np.array(center)
    def cam_from_img(self,xy):
        return (xy-self.center)/self.focal
    def img_from_cam(self,xyz):
        return xyz[:,:2]/xyz[:,2:]*self.focal+self.center


def test_calibrated_crop_changes_pixels_not_rays():
    xy=np.array([[960,540],[1200,600]],dtype=float)
    output,error=module.convert_pixels(xy,Pinhole(1600,[960,540]),Pinhole(1600,[950,535]))
    assert np.allclose(output,xy-[10,5]) and error<1e-12


def test_empty_observations_do_not_invent_a_point():
    output,error=module.convert_pixels([],None,None)
    assert output.shape==(0,2) and error==0


def test_bad_projection_does_not_silently_change_input_calibration():
    class Bad(Pinhole):
        def cam_from_img(self,xy):
            return super().cam_from_img(xy)+1
    with pytest.raises(ValueError):
        module.convert_pixels([[100,100]],Pinhole(1600,[960,540]),Bad(1600,[950,535]))
