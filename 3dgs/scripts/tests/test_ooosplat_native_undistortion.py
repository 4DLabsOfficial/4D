"""Opt-in integration tests of the installed COLMAP, never a mocked warp.

Run with OOOSPLAT_TEST_NATIVE_UNDISTORTION=1 on A100. Tests use temporary
synthetic models, no GPU and no production job/service changes.
"""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ooosplat_engine import NATIVE_COLMAP, NATIVE_LIBRARIES
from ooosplat_multicamera import (
    PHOTO_PROFILE,
    PHOTO_PROFILE_VARIABLE,
    PROFILE,
    PROFILE_VARIABLE,
    VIDEO_PROFILE,
    VIDEO_PROFILE_VARIABLE,
    prepare_brush_arguments,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("OOOSPLAT_TEST_NATIVE_UNDISTORTION") != "1",
    reason="native COLMAP integration explicitly enabled only on A100",
)


@pytest.mark.parametrize("channels,distortion", [(3, 0.12), (4, 0.12), (4, 0.0)])
@pytest.mark.parametrize("profile_variable,profile", [
    (VIDEO_PROFILE_VARIABLE, VIDEO_PROFILE), (PHOTO_PROFILE_VARIABLE, PHOTO_PROFILE),
    (PROFILE_VARIABLE, PROFILE),
])
def test_actual_native_warp_preserves_channels_and_publishes_paired_cameras(
    tmp_path, channels, distortion, profile_variable, profile,
):
    np = pytest.importorskip("numpy")
    from PIL import Image

    dataset = tmp_path / "dataset"
    images = dataset / "images"
    images.mkdir(parents=True)
    model = dataset / "sparse/0"
    model.mkdir(parents=True)
    width, height = 320, 240
    yy, xx = np.mgrid[:height, :width]
    image = np.stack(((xx % 256).astype("uint8"), (yy % 256).astype("uint8"),
                      ((xx + yy) % 256).astype("uint8")), axis=-1)
    if channels == 4:
        alpha = ((xx >= 70) & (xx <= 250) & (yy >= 40) & (yy <= 200)).astype("uint8") * 255
        image = np.concatenate((image, alpha[..., None]), axis=-1)
    source = images / "frame_000000.png"
    Image.fromarray(image).save(source)
    (model / "cameras.txt").write_text(f"1 SIMPLE_RADIAL {width} {height} 260 160 120 {distortion}\n")
    (model / "images.txt").write_text("1 1 0 0 0 0 0 0 1 frame_000000.png\n\n")
    (model / "points3D.txt").write_text("# Empty model is sufficient to test lens geometry.\n")
    environment = os.environ.copy()
    environment.update(OOOSPLAT_COLMAP_BACKEND="native-success42",
                       LD_LIBRARY_PATH=NATIVE_LIBRARIES)
    for key in ("OOOSPLAT_MULTICAMERA_PROFILE", VIDEO_PROFILE_VARIABLE, PHOTO_PROFILE_VARIABLE):
        environment.pop(key, None)
    environment[profile_variable] = profile
    environment.pop("LD_PRELOAD", None)
    subprocess.run([str(NATIVE_COLMAP), "model_converter", "--input_path", str(model),
                    "--output_path", str(model), "--output_type", "BIN"],
                   env=environment, check=True, capture_output=True)
    original = {path: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in [source, *(model / name for name in ("cameras.bin", "images.bin", "points3D.bin"))]}
    args = ["--total-steps", "15000", "--max-resolution", "1920", str(dataset)]
    prepared = prepare_brush_arguments(args, environment)
    assert prepared[:-1] == args[:-1]
    target = Path(prepared[-1])
    with Image.open(target / "images" / source.name) as pixels:
        output = np.asarray(pixels)
    assert output.shape[2] == channels, "undistortion must not discard a real Alpha channel"
    if channels == 4:
        assert output[..., 3].min() == 0 and output[..., 3].max() == 255
        if distortion == 0.0:
            assert np.array_equal(output[..., 3], image[..., 3])
    text = tmp_path / "pinhole-text"
    text.mkdir()
    subprocess.run([str(NATIVE_COLMAP), "model_converter", "--input_path", str(target / "sparse/0"),
                    "--output_path", str(text), "--output_type", "TXT"],
                   env=environment, check=True, capture_output=True)
    camera = next(line.split() for line in (text / "cameras.txt").read_text().splitlines()
                  if line and not line.startswith("#"))
    if distortion:
        assert camera[1] == "PINHOLE"
    else:
        assert camera[1] == "SIMPLE_RADIAL" and float(camera[-1]) == 0.0
    assert [int(camera[2]), int(camera[3])] == list(Image.open(target / "images" / source.name).size)
    assert original == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in original}
    assert prepare_brush_arguments(args, environment) == prepared
