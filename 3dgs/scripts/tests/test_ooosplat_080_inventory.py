import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).parents[1] / "experiments/ooosplat080/run.py"
spec = importlib.util.spec_from_file_location("experiment080_run", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def selection(tmp_path):
    indices = list(range(0, 2400, 2))
    paths = []
    for index in indices:
        path = tmp_path / f"frame_{index:010d}.jpg"
        path.write_bytes(b"fixture")
        paths.append(path)
    return {"source_sha256": module.SOURCE_SHA, "selected_count": 1200,
            "selected_source_indices": indices, "bridge_backfill_enabled": False}, paths


def test_exact_ordered_control_is_accepted(selection):
    plan, paths = selection
    assert module.validate_selection(plan, paths) == plan["selected_source_indices"]


def test_another_video_is_rejected(selection):
    plan, paths = selection
    plan["source_sha256"] = "f" * 64
    with pytest.raises(ValueError):
        module.validate_selection(plan, paths)


def test_injected_or_missing_frames_are_rejected(selection):
    plan, paths = selection
    with pytest.raises(ValueError):
        module.validate_selection(plan, paths[:-1])
    plan["bridge_backfill_enabled"] = True
    with pytest.raises(ValueError):
        module.validate_selection(plan, paths)


def test_same_number_different_indices_is_rejected(selection):
    plan, paths = selection
    with pytest.raises(ValueError):
        module.validate_selection(plan, list(reversed(paths)))


def test_raw_frame_symlink_is_not_followed(selection, tmp_path):
    plan, paths = selection
    link = tmp_path / "alias" / paths[0].name
    link.parent.mkdir()
    link.symlink_to(paths[0])
    with pytest.raises(ValueError):
        module.validate_selection(plan, [link, *paths[1:]])


def test_isolated_environment_has_no_old_algorithm_hooks(tmp_path, monkeypatch):
    monkeypatch.setenv("THREE_DGS_API_TOKEN", "do-not-export")
    monkeypatch.setenv("OOOSPLAT_MAIN_MAP_MATCHING_PROFILE", "old")
    monkeypatch.setenv("https_proxy", "do-not-export")
    env = module.environment(tmp_path, 4, "nerfstudio080")
    assert env["CUDA_VISIBLE_DEVICES"] == "4"
    assert "THREE_DGS_API_TOKEN" not in env
    assert "OOOSPLAT_MAIN_MAP_MATCHING_PROFILE" not in env
    assert "https_proxy" not in env


@pytest.mark.parametrize("gpu", [0, 2, 5, 6, 7])
def test_reserved_or_active_cards_are_not_leased(gpu):
    with pytest.raises(ValueError):
        with module.lease(gpu):
            raise AssertionError("must not lease")


def test_other_video_and_short_selection_require_explicit_identity(tmp_path):
    paths = []
    for index in (0, 4, 8, 12):
        path = tmp_path / f"frame_{index:010d}.jpg"
        path.write_bytes(b"fixture")
        paths.append(path)
    plan = {"source_sha256": "a" * 64, "selected_count": 4,
            "selected_source_indices": [0, 4, 8, 12], "bridge_backfill_enabled": False}
    with pytest.raises(ValueError):
        module.validate_selection(plan, paths)
    assert module.validate_selection(plan, paths, expected_sha="a" * 64, expected_count=4) == [0, 4, 8, 12]


@pytest.mark.parametrize("size", [0, 1, 1201])
def test_generic_replay_does_not_remove_the_online_frame_budget(size):
    with pytest.raises(ValueError):
        module.validate_selection({"selected_source_indices": [], "source_sha256": module.SOURCE_SHA,
            "selected_count": size, "bridge_backfill_enabled": False}, [], expected_count=size)
