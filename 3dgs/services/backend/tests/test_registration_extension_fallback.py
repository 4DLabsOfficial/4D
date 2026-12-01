"""Exercise the actual post-registration guard without loading CUDA/COLMAP."""
from __future__ import annotations

import importlib.util
import json
import sys
import time
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    # Only the COLMAP import boundary is stubbed. The real guard and its JSON
    # hand-off/exit code execute, and the real shell tests cover the 42 routing.
    monkeypatch.setitem(sys.modules, "pycolmap", types.ModuleType("pycolmap"))
    remap = types.ModuleType("remap_worldmirror_seed")
    remap.remap_seed_to_database = lambda *args: None
    monkeypatch.setitem(sys.modules, "remap_worldmirror_seed", remap)
    spec = importlib.util.spec_from_file_location(
        "registration_extension_under_test", REPO_ROOT / "scripts/register_scene_frames.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check(adapter, tmp_path, *, available, registered, minimum=8, active_count=64):
    seeds = {f"wm_{i}" for i in range(64)}
    active = {f"wm_{i}" for i in range(active_count)}
    extra = {f"extra_{i}" for i in range(available)}
    return adapter._check_registered_extra_frames(
        tmp_path,
        image_names=seeds | extra,
        seed_names=seeds,
        registered_names=active | {f"extra_{i}" for i in range(registered)},
        minimum=minimum,
        active_seed_names=active,
        skipped_seed_names=sorted(seeds - active),
        disconnected_seed_names=set(),
        zero_track_seed_names=set(),
        timings={"fixed_seed_global_ba_seconds": 0.1},
        total_started=time.perf_counter() - 1,
    )


def test_real_84_image_7_extra_failure_requests_existing_recovery(adapter, tmp_path):
    with pytest.raises(SystemExit) as error:
        check(adapter, tmp_path, available=20, registered=7, active_count=57)
    assert error.value.code == 42
    report = json.loads((tmp_path / "fallback_request.json").read_text())
    assert report["status"] == "independent_sfm_required"
    assert report["reason"] == "insufficient_additional_real_frame_registration"
    assert report["additional_registered_images"] == 7
    assert report["available_additional_images"] == 20
    assert report["required_extra_registered"] == 8
    assert report["configured_min_extra_registered"] == 8
    assert report["input_images"] == 84
    assert report["registered_images"] == 64
    assert report["active_worldmirror_seed_images"] == 57
    assert report["timings"]["fixed_seed_global_ba_seconds"] == 0.1


@pytest.mark.parametrize("available,registered", [(16, 8), (16, 16), (7, 7), (1, 1), (0, 0)])
def test_sufficient_or_all_available_extension_is_accepted(
    adapter, tmp_path, available, registered
):
    result = check(adapter, tmp_path, available=available, registered=registered)
    assert len(result) == registered
    assert not (tmp_path / "fallback_request.json").exists()


def test_small_input_still_requires_all_available_extra_images(adapter, tmp_path):
    with pytest.raises(SystemExit) as error:
        check(adapter, tmp_path, available=7, registered=6)
    assert error.value.code == 42
    report = json.loads((tmp_path / "fallback_request.json").read_text())
    assert report["required_extra_registered"] == 7
    assert report["configured_min_extra_registered"] == 8


def test_negative_requirement_is_rejected(adapter, tmp_path):
    with pytest.raises(ValueError, match="nonnegative"):
        check(adapter, tmp_path, available=16, registered=7, minimum=-1)
