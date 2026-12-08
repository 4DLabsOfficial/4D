"""Video adapter regression: only dependencies/pixels are stubbed, main is real."""
import importlib.util
import json
import sys
import types
from pathlib import Path

import numpy as np


def test_video_seeds_and_dense_views_share_chronological_filename_namespace(tmp_path, monkeypatch):
    cv2 = types.ModuleType("cv2")
    cv2.CAP_PROP_FPS, cv2.CAP_PROP_FRAME_COUNT = 1, 2
    cv2.VideoCapture = lambda _: types.SimpleNamespace(
        isOpened=lambda: True, get=lambda prop: 30.0 if prop == 1 else 120,
        release=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "cv2", cv2)
    inference = types.ModuleType("hyworld2.worldrecon.hyworldmirror.utils.inference_utils")
    inference.prepare_input = lambda *args, **kwargs: (["seed0", "seed30", "seed90"], None)
    inference.compute_adaptive_target_size = lambda paths, size: size
    inference.prepare_images_to_tensor = lambda paths, **kwargs: np.zeros((1, len(paths), 3, 8, 12))
    monkeypatch.setitem(sys.modules, inference.__name__, inference)
    script = Path(__file__).resolve().parents[1] / "prepare_scene_hybrid_frames.py"
    spec = importlib.util.spec_from_file_location("hybrid_filename_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_read_selection_metadata", lambda _: ([0, 30, 90], {}))
    monkeypatch.setattr(module, "_extract_clearest_dense_frames", lambda *args: [
        (1, tmp_path / "raw1.jpg", 90), (31, tmp_path / "raw31.jpg", 100),
        (91, tmp_path / "raw91.jpg", 110),
    ])
    monkeypatch.setattr(module, "_save_tensor_jpeg", lambda image, path: path.write_bytes(b"image"))
    video = tmp_path / "phone.mp4"
    video.touch()
    manifest = tmp_path / "manifest.json"
    monkeypatch.setattr(sys, "argv", ["prepare", "--input-video", str(video),
        "--worldmirror-dir", str(tmp_path / "wm"), "--dense-dir", str(tmp_path / "dense"),
        "--temp-root", str(tmp_path / "temp"), "--manifest", str(manifest),
        "--min-worldmirror-frames", "3", "--max-worldmirror-frames", "3", "--dense-fps", "8"])
    module.main()
    report = json.loads(manifest.read_text())
    names = report["database_image_order"]
    assert names == sorted(names) == [f"frame_{i:08d}.jpg" for i in (0, 1, 30, 31, 90, 91)]
    assert len(report["worldmirror_frames"]) == len(report["additional_real_frames"]) == 3
    assert report["dense_fps"] == 8 and report["source_fps"] == 30
    for seed in report["worldmirror_frames"]:
        assert (tmp_path / "wm" / seed["name"]).read_bytes() == (tmp_path / "dense" / seed["name"]).read_bytes()
