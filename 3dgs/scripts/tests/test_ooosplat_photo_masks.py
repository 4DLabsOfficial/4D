import json
from pathlib import Path
import sys

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ooosplat_photo_masks import filter_features, native_photo_masks


def test_rgb_path_does_not_modify_features(tmp_path):
    assert native_photo_masks(tmp_path / "database.db") is None
    (tmp_path / "splatcapture-processing.json").write_text(json.dumps({"commands":
        [{"command":"feature_extractor", "effective_arguments":["feature_extractor","--image_path","images"]}]}))
    assert native_photo_masks(tmp_path / "database.db") is None


def test_native_alpha_motion_mask_filters_the_same_feature_indices(tmp_path):
    h5py = pytest.importorskip("h5py")
    masks = tmp_path / "masks"
    masks.mkdir()
    opacity = np.zeros((8, 10), dtype=np.uint8)
    opacity[3, 2] = 128
    opacity[4, 3] = 127
    Image.fromarray(opacity).save(masks / "frame.png.png")
    (tmp_path / "splatcapture-processing.json").write_text(json.dumps({"commands":
        [{"command":"feature_extractor", "effective_arguments":["feature_extractor","--ImageReader.mask_path",str(masks)]}]}))
    assert native_photo_masks(tmp_path / "database.db") == masks
    features = tmp_path / "sp.h5"
    with h5py.File(features,"x") as handle:
        view = handle.create_group("sp.png")
        view.create_dataset("keypoints", data=[[2,3],[3,4],[30,7]]).attrs["uncertainty"] = 2.
        view.create_dataset("image_size",data=[10,8])
        view.create_dataset("descriptors",data=[[1,2,3],[4,5,6]])
        view.create_dataset("scores",data=[.1,.2,.3])
    assert filter_features(features,{"frame.png":"sp.png"},masks) == {
        "masked_views":1,"keypoints_before":3,"keypoints_after":1}
    with h5py.File(features) as handle:
        view = handle["sp.png"]
        np.testing.assert_equal(view["keypoints"][...],[[2,3]])
        assert view["keypoints"].attrs["uncertainty"] == 2.
        np.testing.assert_equal(view["descriptors"][...],[[1],[4]])
        np.testing.assert_equal(view["scores"][...],[.1])
