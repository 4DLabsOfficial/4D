"""Verify actual pinned Sharp Frames selection against video budget invariants."""

from __future__ import annotations

import importlib
import shutil
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest


@pytest.fixture
def upstream(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    adapter = importlib.import_module("ooosplat_sharp_frames")
    focus, methods = adapter.load_upstream()
    return adapter, focus, methods


def records(scores):
    return [{"index": i, "source_index": i * 5, "source_video": "test.mp4",
             "sharpnessScore": score} for i, score in enumerate(scores)]


def test_high_scores_at_start_do_not_drop_later_video_sections(upstream):
    adapter, _, methods = upstream
    scores = [1000.0] * 10 + [1.0] * 70
    selected = methods.select_best_n_frames_core(records(scores), 8, adapter.MIN_BUFFER)
    assert len(selected) == 8
    assert all(slot * 10 <= item["index"] < (slot + 1) * 10
               for slot, item in enumerate(selected))
    assert all(b["index"] - a["index"] >= adapter.MIN_BUFFER + 1
               for a, b in pairwise(selected))


def test_short_video_retains_native_spacing_instead_of_fabricating_target(upstream):
    adapter, _, methods = upstream
    target, candidates = adapter.frame_budgets({"total_frames": 180, "duration": 6.0})
    assert target == candidates == 180  # No 12 FPS pre-decimation.
    selected = methods.select_best_n_frames_core(
        records([1.0] * candidates), target, adapter.MIN_BUFFER,
    )
    assert len(selected) == 45
    assert selected[0]["index"] < 4 and selected[-1]["index"] >= 176
    assert all(b["index"] - a["index"] >= 4 for a, b in pairwise(selected))


def test_long_video_target_and_exact_source_indices(upstream):
    adapter, _, methods = upstream
    target, candidates = adapter.frame_budgets({"total_frames": 25926, "duration": 864.0})
    assert target == 1200 and candidates == 25926
    selected = methods.select_best_n_frames_core(
        records([float(i % 31) for i in range(candidates)]), target, adapter.MIN_BUFFER,
    )
    assert len(selected) == 1200
    assert len({item["source_index"] for item in selected}) == 1200
    assert all(item["source_index"] == item["index"] * 5 for item in selected)
    assert all(b["index"] - a["index"] >= 4 for a, b in pairwise(selected))


def test_sharp_budget_preserves_native_wire_contract_and_selection_limit(upstream):
    adapter, _, _ = upstream
    previous = importlib.import_module("ooosplat_dynamic_frames")
    assert adapter.INITIAL_LIMIT == 1200
    # The pinned CLI requires this legacy wire value. It is no longer an
    # effective input allowance because the native Bridge trigger is disabled.
    assert adapter.TOTAL_LIMIT == 2000
    assert previous.INITIAL_LIMIT == 1800


def test_real_upstream_focus_score_prefers_clear_texture(upstream):
    import cv2
    import numpy as np

    _, focus, _ = upstream
    yy, xx = np.indices((288, 512))
    clear = (((xx // 8 + yy // 8) % 2) * 255).astype(np.uint8)
    blurred = cv2.GaussianBlur(clear, (19, 19), 5)
    assert focus.calculate_focus_score(clear) > focus.calculate_focus_score(blurred)


def test_source_pin_rejects_changed_implementation(upstream, monkeypatch):
    adapter, _, _ = upstream
    monkeypatch.setitem(adapter.SOURCE_HASHES, "focus_scoring.py", "0" * 64)
    with pytest.raises(RuntimeError, match="modified Sharp Frames"):
        adapter.load_upstream()


def test_passthrough_retains_source_frames_with_duplicate_timestamps(upstream, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg unavailable")
    adapter, _, _ = upstream
    source = tmp_path / "duplicate-timestamps.mkv"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=30:duration=2",
         "-vf", "setpts='if(between(N,10,13),9,N)/(30*TB)'",
         "-vsync", "0", "-c:v", "ffv1", str(source)],
        check=True, capture_output=True,
    )
    old_root = tmp_path / "vfr"
    old_root.mkdir()
    old_frames = old_root / "proxy"
    old_frames.mkdir()
    old_filter = old_root / "filter.ffscript"
    old_filter.write_text("scale=512:512:force_original_aspect_ratio=decrease:flags=area\n")
    command = adapter.analysis_extraction_command(source, old_filter, old_frames)
    command[command.index("-vsync") + 1] = "vfr"
    time_base = command.index("-enc_time_base")
    del command[time_base:time_base + 2]  # Reproduce the old command exactly.
    subprocess.run(command, check=True, capture_output=True)
    assert len(list(old_frames.glob("*.png"))) < 60  # Reproduce the old loss.
    fixed_root = tmp_path / "passthrough"
    fixed_root.mkdir()
    paths = adapter.extract_analysis_frames(source, fixed_root, 60)
    assert len(paths) == 60
    assert paths[0].name == "frame_00000000.png"
    assert paths[-1].name == "frame_00000059.png"
    manifest = adapter.select(source, tmp_path / "plan.json")
    assert manifest["candidate_source_indices"] == list(range(60))
    assert manifest["selected_count"] == 15  # Official min_buffer=3 retained.
    assert manifest["total_budget"] == 2000
    assert manifest["effective_input_budget"] == manifest["selected_count"]
    assert manifest["bridge_backfill_enabled"] is False
    assert manifest["selector"]["decoded_candidate_count"] == 60
    assert manifest["selector"]["decoder_fps_mode"] == "passthrough"


def test_decoder_count_check_still_refuses_unusable_single_frame(upstream, tmp_path, monkeypatch):
    adapter, _, _ = upstream

    def decode(*args, **kwargs):
        (tmp_path / "proxy/frame_00000000.png").touch()

    monkeypatch.setattr(adapter.subprocess, "run", decode)
    with pytest.raises(RuntimeError, match="too few usable source frames: 1"):
        adapter.extract_analysis_frames(tmp_path / "input.mp4", tmp_path, 2)


def test_metadata_overcount_uses_actual_contiguous_inventory(upstream, tmp_path, monkeypatch):
    adapter, _, _ = upstream

    def decode(*args, **kwargs):
        for index in range(4):
            (tmp_path / f"proxy/frame_{index:08d}.png").touch()

    monkeypatch.setattr(adapter.subprocess, "run", decode)
    paths = adapter.extract_analysis_frames(tmp_path / "input.mp4", tmp_path, 5)
    assert [path.name for path in paths] == [f"frame_{index:08d}.png" for index in range(4)]


def test_metadata_count_is_not_used_as_selection_budget(upstream, tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg unavailable")
    adapter, _, _ = upstream
    source = tmp_path / "actual-60-frames.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=30:duration=2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)],
        check=True, capture_output=True,
    )
    real_probe = adapter.probe
    monkeypatch.setattr(adapter, "probe", lambda path: {**real_probe(path), "total_frames": 61})
    manifest = adapter.select(source, tmp_path / "plan.json")
    assert manifest["source_video"]["total_frames"] == 61  # Native source identity, not falsified.
    assert manifest["metadata_frame_count"] == 61
    assert manifest["decoded_total_frames"] == manifest["candidate_count"] == 60
    assert manifest["candidate_source_indices"] == list(range(60))
    assert manifest["initial_budget"] == 60
    assert manifest["selected_count"] == 15
    assert all(index < 60 for index in manifest["selected_source_indices"])
    assert manifest["bridge_backfill_enabled"] is False


def test_normal_video_pixels_and_best_n_are_unchanged(upstream, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg unavailable")
    import cv2
    import numpy as np

    adapter, focus, methods = upstream
    source = tmp_path / "normal.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=30:duration=2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)],
        check=True, capture_output=True,
    )
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    legacy_filter = tmp_path / "legacy.ffscript"
    legacy_filter.write_text("scale=512:512:force_original_aspect_ratio=decrease:flags=area\n")
    command = adapter.analysis_extraction_command(source, legacy_filter, legacy)
    time_base = command.index("-enc_time_base")
    del command[time_base:time_base + 2]
    subprocess.run(command, check=True, capture_output=True)
    fixed = tmp_path / "fixed"
    fixed.mkdir()
    paths = adapter.extract_analysis_frames(source, fixed, 60)
    old_paths = sorted(legacy.glob("frame_*.png"))
    assert len(paths) == len(old_paths) == 60
    for old, new in zip(old_paths, paths, strict=True):
        assert np.array_equal(cv2.imread(str(old)), cv2.imread(str(new)))
    scores = [float(focus.calculate_focus_score(cv2.imread(str(path)))) for path in old_paths]
    expected = methods.select_best_n_frames_core(
        [{"index": i, "source_index": i, "sharpnessScore": value}
         for i, value in enumerate(scores)], 60, adapter.MIN_BUFFER,
    )
    manifest = adapter.select(source, tmp_path / "plan.json")
    assert manifest["selected_source_indices"] == [item["source_index"] for item in expected]


def test_decoder_failure_is_not_hidden_by_inventory_reconciliation(upstream, tmp_path, monkeypatch):
    adapter, _, _ = upstream

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "ffmpeg")

    monkeypatch.setattr(adapter.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        adapter.extract_analysis_frames(tmp_path / "input.mp4", tmp_path, 60)


def test_selected_original_images_match_analysis_ordinals(upstream, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg unavailable")
    import cv2
    import numpy as np

    adapter, _, _ = upstream
    expression = importlib.import_module("ooosplat_dynamic_frames").balanced_expression
    source = tmp_path / "ordinals.mkv"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=30:duration=2",
         "-vf", "setpts='if(between(N,10,13),9,N)/(30*TB)'",
         "-vsync", "0", "-c:v", "ffv1", str(source)],
        check=True, capture_output=True,
    )
    analysis = tmp_path / "analysis"
    analysis.mkdir()
    inventory = adapter.extract_analysis_frames(source, analysis, 61)
    assert len(inventory) == 60
    selected = adapter.select(source, tmp_path / "plan.json")["selected_source_indices"]
    extraction = tmp_path / "selected"
    extraction.mkdir()
    script = tmp_path / "selected.ffscript"
    script.write_text("select='" + expression(selected)
                      + "',scale=512:512:force_original_aspect_ratio=decrease:flags=area\n")
    # The deployed native CLI's selection strategy, not the proxy timestamp policy.
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(source),
         "-filter_script:v", str(script), "-vsync", "vfr", "-start_number", "0",
         str(extraction / "frame_%08d.png")], check=True, capture_output=True,
    )
    extracted = sorted(extraction.glob("*.png"))
    assert len(extracted) == len(selected)
    for index, image in zip(selected, extracted, strict=True):
        assert np.array_equal(cv2.imread(str(inventory[index])), cv2.imread(str(image)))


def test_decoder_rejects_noncontiguous_source_indices(upstream, tmp_path, monkeypatch):
    adapter, _, _ = upstream

    def decode(*args, **kwargs):
        for index in (0, 2):
            (tmp_path / f"proxy/frame_{index:08d}.png").touch()

    monkeypatch.setattr(adapter.subprocess, "run", decode)
    with pytest.raises(RuntimeError, match="not contiguous"):
        adapter.extract_analysis_frames(tmp_path / "input.mp4", tmp_path, 2)
