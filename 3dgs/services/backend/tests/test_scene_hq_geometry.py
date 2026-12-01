import importlib.util
import math
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/scene_frame_geometry.py"
spec = importlib.util.spec_from_file_location("scene_frame_geometry", SCRIPT)
geometry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(geometry)


@pytest.mark.parametrize(
    "size", [(1920, 1080), (1080, 1920), (3840, 2160), (640, 480), (2560, 3840)]
)
def test_intrinsics_project_to_the_same_real_pixel(size):
    mapping = geometry.frame_geometry(*size, 952, 1920)["worldmirror_to_dense"]
    mw, mh = mapping["source_size"]
    dw, dh = mapping["target_size"]
    old = [803.2, 815.4, mw / 2, mh / 2]
    new = geometry.transform_pinhole(old, mapping, [mw, mh], [dw, dh])
    for x, y, z in [(0, 0, 1), (0.2, -0.3, 2), (-0.7, 0.6, 1.4)]:
        u, v = old[0] * x / z + old[2], old[1] * y / z + old[3]
        assert new[0] * x / z + new[2] == pytest.approx(
            mapping["scale_x"] * u + mapping["translate_x"]
        )
        assert new[1] * y / z + new[3] == pytest.approx(
            mapping["scale_y"] * v + mapping["translate_y"]
        )
    assert max(dw, dh) <= min(1920, max(size))


def test_patch_rounding_requires_independent_fx_fy():
    mapping = geometry.frame_geometry(1920, 1080, 952, 1920)["worldmirror_to_dense"]
    assert mapping["source_size"] == [952, 532]
    assert mapping["scale_x"] != mapping["scale_y"]


def test_mapping_rejects_wrong_images_or_nonfinite_focal():
    mapping = geometry.frame_geometry(1920, 1080, 952, 1920)["worldmirror_to_dense"]
    with pytest.raises(ValueError, match="dimensions"):
        geometry.transform_pinhole([800, 800, 476, 266], mapping, [952, 534], [1920, 1080])
    with pytest.raises(ValueError, match="nonfinite"):
        geometry.transform_pinhole([math.nan, 800, 476, 266], mapping, [952, 532], [1920, 1080])


def test_real_rgba_keeps_original_and_creates_colmap_mask(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    source = tmp_path / "source.png"
    image = Image.new("RGBA", (100, 80), (50, 80, 120, 255))
    image.putpixel((0, 0), (255, 0, 0, 0))
    image.save(source)
    dense = tmp_path / "dense.png"
    data = geometry.preserve_real_frame(
        source, dense, 98, 1920, tmp_path / "original", tmp_path / "masks"
    )
    assert data["dense_size"] == [100, 80]
    assert (tmp_path / "original/dense.png").read_bytes() == source.read_bytes()
    assert Image.open(dense).mode == "RGBA"
    mask = Image.open(tmp_path / "masks/dense.png.png")
    assert mask.getpixel((0, 0)) == 0
    assert mask.getpixel((1, 0)) == 255


def test_rgb_video_does_not_gain_an_alpha_mask(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    source = tmp_path / "source.jpg"
    Image.new("RGB", (100, 80)).save(source)
    data = geometry.preserve_real_frame(
        source, tmp_path / "dense.jpg", 98, 1920, tmp_path / "original", tmp_path / "masks"
    )
    assert data["has_alpha"] is False
    assert not (tmp_path / "masks").exists()
