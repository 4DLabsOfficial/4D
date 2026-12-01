import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preview_timing.py"
spec = importlib.util.spec_from_file_location("preview_timing", SCRIPT)
timing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timing)


def test_sparse_cameras_preserve_source_duration_and_gaps():
    assert timing.presentation_counts([0.0, 1.0, 9.0], 10, 2) == [2, 16, 2]


def test_missing_start_and_end_hold_boundary_views():
    assert timing.presentation_counts([2.0, 5.0], 10, 1) == [5, 5]


def test_noninteger_duration_rounds_by_less_than_one_output_frame():
    counts = timing.presentation_counts([0, 0.1, 0.2], 32.875, 30)
    assert sum(counts) == 987
    assert 0 <= sum(counts) / 30 - 32.875 < 1 / 30


@pytest.mark.parametrize("times,duration,fps", [
    ([], 1, 30), ([1, 0], 2, 30), ([0], 0, 30), ([0], 1, 0),
    ([float("nan")], 2, 30), ([0], 1, float("inf")), ([2], 1, 30),
])
def test_invalid_timelines_rejected(times, duration, fps):
    with pytest.raises(ValueError):
        timing.presentation_counts(times, duration, fps)


def test_manifest_uses_source_indices_not_observation_count(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"source_fps": 60, "source_total_frames": 600,
        "worldmirror_frames": [{"name": "seed.jpg", "source_frame_index": 60}],
        "additional_real_frames": []}))
    result = timing.source_timeline(["seed.jpg", "zz_frame_00000300.jpg"], manifest)
    assert result["source_times_seconds"] == [1, 5]
    assert result["duration_seconds"] == 10


def test_vfr_uses_presentation_timestamps(tmp_path, monkeypatch):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"source_fps": 3, "source_total_frames": 3}))
    monkeypatch.setattr(timing.subprocess, "check_output", lambda *a, **k: json.dumps({
        "frames": [{"best_effort_timestamp_time": "5"},
                   {"best_effort_timestamp_time": "5.1"},
                   {"best_effort_timestamp_time": "5.8", "pkt_duration_time": "0.2"}]}))
    result = timing.source_timeline(["frame_0.jpg", "frame_2.jpg"], manifest, tmp_path / "in.mp4")
    assert result["source_times_seconds"] == pytest.approx([0, 0.8])
    assert result["duration_seconds"] == pytest.approx(1)


def test_rounded_container_count_does_not_break_valid_timestamps(tmp_path, monkeypatch):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"source_fps": 3, "source_total_frames": 4}))
    monkeypatch.setattr(timing.subprocess, "check_output", lambda *a, **k: json.dumps({
        "frames": [{"best_effort_timestamp_time": "0"},
                   {"best_effort_timestamp_time": "0.3"},
                   {"best_effort_timestamp_time": "0.6", "pkt_duration_time": "0.4"}]}))
    result = timing.source_timeline(["frame_0.jpg", "frame_2.jpg"], manifest, tmp_path / "in.mp4")
    assert result["duration_seconds"] == pytest.approx(1)
    assert result["source_times_seconds"] == pytest.approx([0, 0.6])


def test_photos_have_explicit_display_interval_not_fake_capture_fps(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"input_kind": "images", "source_fps": None,
                                   "source_total_frames": 263, "preview_seconds_per_image": 0.5}))
    result = timing.source_timeline(["wm_frame_0.png", "zz_frame_262.png"], manifest)
    assert result["duration_seconds"] == 131.5
    assert result["method"] == "ordered_image_slideshow_not_capture_time"
    assert result["source_times_seconds"] == [0, 131]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_parallel_probe_preserves_real_bframe_vfr_timeline(tmp_path, monkeypatch):
    video = tmp_path / "vfr.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x120:r=30:d=2",
        "-vf", "select='not(mod(n,3))+not(mod(n,7))'", "-vsync", "vfr",
        "-c:v", "libx264", "-bf", "3", "-x264-params", "b-adapt=0", "-threads", "2", str(video),
    ], check=True)
    legacy_command = [
        "ffprobe", "-v", "error", "-threads", "1", "-select_streams", "v:0",
        "-show_frames", "-show_entries",
        "frame=best_effort_timestamp_time,pkt_duration_time,duration_time,pict_type",
        "-of", "json", str(video),
    ]
    legacy = json.loads(subprocess.check_output(legacy_command, text=True))["frames"]
    assert any(frame["pict_type"] == "B" for frame in legacy)
    pts = [float(frame["best_effort_timestamp_time"]) for frame in legacy]
    assert len({round(b - a, 4) for a, b in zip(pts, pts[1:], strict=False)}) > 1
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"source_fps": 30, "source_total_frames": len(pts)}))
    original_probe = timing.subprocess.check_output
    commands = []

    def probe(command, **kwargs):
        commands.append(command)
        return original_probe(command, **kwargs)

    monkeypatch.setattr(timing.subprocess, "check_output", probe)
    result = timing.source_timeline(
        [f"frame_{i}.jpg" for i in range(len(pts))], manifest, video,
    )
    assert commands[0][commands[0].index("-threads") + 1] == "8"
    assert result["source_times_seconds"] == [p - pts[0] for p in pts]
    duration = pts[-1] - pts[0] + float(
        legacy[-1].get("duration_time") or legacy[-1].get("pkt_duration_time") or 1 / 30
    )
    assert result["duration_seconds"] == duration
