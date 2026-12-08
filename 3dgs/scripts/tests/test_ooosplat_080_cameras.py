import importlib.util
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
spec=importlib.util.spec_from_file_location('cameras080',DIRECTORY/'cameras.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def reconstruction():
    image=SimpleNamespace(name='frame_0000000100.jpg',camera_id=1,has_pose=True,
        cam_from_world=lambda:SimpleNamespace(matrix=lambda:np.eye(4)[:3]))
    camera=SimpleNamespace(model_name='PINHOLE',width=1920,height=1080,params=[1600,1600,960,540])
    return SimpleNamespace(images={1:image},cameras={1:camera})


def test_full_timeline_keeps_unregistered_frames_and_real_time_not_fps_guess():
    times={'frame_0000000008.jpg':.12,'frame_0000000100.jpg':3.719}
    record=module.timeline_records(reconstruction(),Path('/new-dataset'),times,20.1,2)
    assert record['prepared_frames']==2 and len(record['views'])==1
    assert record['views'][0]['timestamp']==3.719 and record['duration']==20.1
    assert record['frame_timestamps']==times


def test_missing_timestamp_for_a_registered_camera_is_not_fabricated():
    with pytest.raises(ValueError):
        module.timeline_records(reconstruction(),Path('/new'),{'other.jpg':1},20.1,1)


def test_invalid_source_pts_is_not_accepted():
    with pytest.raises(ValueError):
        module.timeline_records(reconstruction(),Path('/new'),{'frame_0000000100.jpg':float('nan')},20.1,1)
