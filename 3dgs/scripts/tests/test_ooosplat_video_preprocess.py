"""CPU regression and real FFmpeg tests; no GPU or server service is touched."""

import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from ooosplat_multicamera import (  # noqa: E402
    VIDEO_PROFILE,
    png_has_alpha,
    prepare_brush_arguments,
    undistortion_plan,
)
from ooosplat_video_preprocess import configuration, configure_environment  # noqa: E402
from ooosplat_video_quality import (  # noqa: E402
    analysis_dimensions,
    candidate_windows,
    choose_frames,
    refine_plan,
    select_expression,
)


@pytest.mark.parametrize("indices,total", [([0], 1), ([0, 7], 8), ([0, 4, 8, 12], 13),
                                           (list(range(30)), 30), ([0, 3, 7, 11, 15], 16)])
def test_windows_are_unique_count_preserving_and_bounded(indices, total):
    windows = candidate_windows(indices, total)
    flattened = [index for window in windows for index in window]
    assert len(flattened) == len(set(flattened))
    assert windows[0] == [indices[0]]
    assert windows[-1] == [indices[-1]]
    for nominal, window in zip(indices, windows):
        assert nominal in window
        assert all(0 <= index < total and abs(index - nominal) <= 2 for index in window)
    assert choose_frames(indices, windows, dict.fromkeys(flattened, 0.0)) == indices


def test_prefers_clarity_without_dropping_blurry_frames_or_reordering():
    indices = [0, 5, 10, 15]
    windows = candidate_windows(indices, 16)
    scores = dict.fromkeys([i for window in windows for i in window], 0.0)
    scores.update({6: 20.0, 9: 10.0})
    assert choose_frames(indices, windows, scores) == [0, 6, 9, 15]


@pytest.mark.parametrize("indices,total", [([], 10), ([1, 1], 10), ([3, 2], 10), ([-1, 3], 10), ([0, 10], 10)])
def test_invalid_inventories_are_not_silently_truncated(indices, total):
    with pytest.raises(ValueError):
        candidate_windows(indices, total)


@pytest.mark.parametrize("score", [math.nan, math.inf, -1.0])
def test_invalid_scores_are_not_a_quality_gate(score):
    with pytest.raises(ValueError):
        choose_frames([0, 3], [[0], [3]], {0: score, 3: 0.0})


def test_orientation_is_only_used_for_small_analysis_images():
    assert analysis_dimensions({"width": 1920, "height": 1080, "rotation": 90}) == (270, 480)
    assert analysis_dimensions({"width": 720, "height": 1280}) == (270, 480)
    assert analysis_dimensions({"width": 96, "height": 64}) == (96, 64)


@pytest.mark.parametrize("mode,clarity,geometry", [
    ("off", False, False), ("clarity", True, False), ("undistort", False, True), ("both", True, True),
])
def test_four_ablation_modes_are_explicit(mode, clarity, geometry):
    settings = configuration(mode)
    assert bool(settings["clarity_profile"]) == clarity
    assert bool(settings["geometry_profile"]) == geometry
    environment = {"OOOSPLAT_VIDEO_PREPROCESS": mode}
    configure_environment(environment, video=True, script="/experiment/helper.py")
    assert ("OOOSPLAT_VIDEO_CLARITY_PROFILE" in environment) == clarity
    assert ("OOOSPLAT_VIDEO_GEOMETRY_PROFILE" in environment) == geometry
    assert "OOOSPLAT_MULTICAMERA_PROFILE" not in environment


def test_image_inputs_cannot_inherit_video_experiment_flags():
    environment = {"OOOSPLAT_VIDEO_PREPROCESS": "both",
                   "OOOSPLAT_VIDEO_GEOMETRY_PROFILE": VIDEO_PROFILE,
                   "OOOSPLAT_VIDEO_CLARITY_PROFILE": "local-clarity-window-v1"}
    settings = configure_environment(environment, video=False, script="/helper.py")
    assert settings["mode"] == "off"
    assert "OOOSPLAT_VIDEO_GEOMETRY_PROFILE" not in environment
    assert "OOOSPLAT_VIDEO_CLARITY_PROFILE" not in environment
    with pytest.raises(ValueError):
        configuration("worldmirror")


def test_video_undistortion_keeps_originals_shared_calibration_and_presets(tmp_path):
    dataset = tmp_path / "dataset"
    model = dataset / "sparse/0"
    model.mkdir(parents=True)
    (dataset / "images").mkdir()
    for name in ("cameras.bin", "images.bin", "points3D.bin"):
        (model / name).write_bytes(b"source-model")
    plan = undistortion_plan(dataset, VIDEO_PROFILE)
    assert plan["profile"] == VIDEO_PROFILE
    assert "shared video" in plan["camera_model_for_training"]
    assert plan["raw_dataset_retained"] and not plan["additional_downsampling"]
    assert plan["arguments"][plan["arguments"].index("--max_image_size") + 1] == "-1"

    def undistort(command, **kwargs):
        target = Path(command[command.index("--output_path") + 1])
        (target / "sparse").mkdir(parents=True)
        (target / "images").mkdir()
        for name in ("cameras.bin", "images.bin", "points3D.bin"):
            (target / "sparse" / name).write_bytes(b"pinhole-model")

    args = ["--total-steps", "15000", "--max-resolution", "1920", str(dataset)]
    with patch("ooosplat_multicamera.subprocess.run", side_effect=undistort) as run:
        prepared = prepare_brush_arguments(args, {"OOOSPLAT_VIDEO_GEOMETRY_PROFILE": VIDEO_PROFILE})
        assert run.call_count == 1
        assert prepared[:-1] == args[:-1]
        assert prepared[-1] != args[-1]
        assert prepare_brush_arguments(args, {"OOOSPLAT_VIDEO_GEOMETRY_PROFILE": VIDEO_PROFILE}) == prepared
        assert run.call_count == 1
    assert all((model / name).read_bytes() == b"source-model"
               for name in ("cameras.bin", "images.bin", "points3D.bin"))


@pytest.fixture
def video(tmp_path):
    source = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc2=size=96x64:rate=12:duration=1", "-threads", "1",
                    "-pix_fmt", "yuv420p", str(source)], check=True)
    return source


def request(indices=None):
    indices = indices or [0, 3, 6, 9, 11]
    frames = [{"sourceFrameIndex": i, "timestampSeconds": i / 12.0} for i in indices]
    return {"video": {"width": 96, "height": 64, "rotation": 0},
            "selected_frames": frames[::2], "candidate_frames": frames}


def test_real_ffmpeg_refinement_retains_pts_resolution_and_input_bytes(video):
    original = video.read_bytes()
    result = refine_plan(video, request())
    assert result["selected_count_before"] == result["selected_count_after"] == 3
    assert result["candidate_count_before"] == result["candidate_count_after"] == 5
    assert not result["final_resolution_changed"]
    assert result["blur_threshold"] is None
    assert video.read_bytes() == original
    assert all(item["chosen_score"] >= item["nominal_score"] for item in result["decisions"])
    candidates = {f["sourceFrameIndex"] for f in result["candidate_frames"]}
    for frame in result["selected_frames"]:
        assert frame["sourceFrameIndex"] in candidates
        assert frame["timestampSeconds"] == pytest.approx(frame["sourceFrameIndex"] / 12, abs=1e-5)
    assert len(select_expression(list(range(1000)))) < 25000


def test_all_frame_input_is_not_reduced(video):
    result = refine_plan(video, request(list(range(12))))
    assert [frame["sourceFrameIndex"] for frame in result["candidate_frames"]] == list(range(12))
    assert result["changed_initial_frames"] == 0


def test_real_rotation_and_variable_frame_timestamps(video, tmp_path):
    vfr = tmp_path / "vfr.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(video),
                    "-vf", "setpts=PTS+if(gte(N\\,6)\\,0.25/TB\\,0)", "-vsync", "vfr",
                    "-threads", "1", str(vfr)], check=True)
    rotated = tmp_path / "rotated.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(vfr),
                    "-c", "copy", "-metadata:s:v:0", "rotate=90", str(rotated)], check=True)
    document = request(list(range(12)))
    document["video"]["rotation"] = 90
    result = refine_plan(rotated, document)
    assert result["analysis_dimensions"] == [64, 96]
    frames = result["candidate_frames"]
    assert len(frames) == 12
    assert frames[6]["timestampSeconds"] > 6 / 12 + 0.2
    assert frames[5]["timestampSeconds"] == pytest.approx(5 / 12, abs=1e-5)


def test_alpha_sampling_preserves_real_mask_and_colmap_pixel_centers():
    import numpy as np
    from ooosplat_video_alpha import sample_alpha

    alpha = np.array([[0, 100], [150, 200]], dtype=np.uint8)
    centers = np.array([[[0.5, 0.5], [1.5, 0.5]], [[0.5, 1.5], [1.5, 1.5]]])
    assert np.array_equal(sample_alpha(alpha, centers), alpha)
    assert sample_alpha(alpha, np.array([[[1.0, 1.0]]])).item() == 112
    assert sample_alpha(alpha, np.array([[[math.nan, 0.5], [5.5, 5.5]]])).tolist() == [[0, 0]]


def test_engine_alpha_detection_needs_only_stdlib_python(tmp_path):
    from PIL import Image

    root = str(SCRIPTS)
    for mode, alpha in (("RGB", False), ("RGBA", True), ("LA", True), ("P", True)):
        path = tmp_path / f"{mode}.png"
        image = Image.new(mode, (8, 8))
        image.save(path, **({"transparency": 0} if mode == "P" else {}))
        assert png_has_alpha(path) == alpha
        # -S disables site-packages exactly like the minimal engine runtime.
        code = (f"import sys; sys.path.insert(0, {root!r}); from pathlib import Path; "
                f"from ooosplat_multicamera import png_has_alpha; "
                f"assert png_has_alpha(Path({str(path)!r})) is {alpha!r}")
        subprocess.run([sys.executable, "-S", "-c", code], check=True)


def test_completed_receipt_can_resume_but_changed_options_cannot(video, tmp_path):
    document = tmp_path / "request.json"
    document.write_text(json.dumps(request()))
    receipt = tmp_path / "receipt.json"
    command = [sys.executable, str(SCRIPTS / "ooosplat_video_quality.py"), "--input", str(video),
               "--request", str(document), "--output", str(receipt)]
    subprocess.run(command, check=True)
    original = receipt.read_bytes()
    resumed = subprocess.run(command, check=True, capture_output=True, text=True)
    assert "Reusing verified" in resumed.stdout
    assert receipt.read_bytes() == original
    document.write_text(json.dumps(request([0, 4, 8, 11])))
    changed = subprocess.run(command, capture_output=True, text=True)
    assert changed.returncode != 0
    assert receipt.read_bytes() == original


def test_algorithm_labels_are_explicit_and_never_add_worldmirror():
    spec = importlib.util.spec_from_file_location("preprocess_pipeline", SCRIPTS / "ooosplat_pipeline.py")
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    for quality in ("fast", "balanced", "high"):
        label = pipeline.algorithm_label(quality, multicamera=False, video_clarity=True, video_undistorted=True)
        assert label == f"ooosplat-video-clarity-undistorted-colmap421-ooobrush10-{quality}"
        assert "worldmirror" not in label and "gsplat" not in label
