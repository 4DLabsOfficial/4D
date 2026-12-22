"""Check the budgeted input adapter; native quality is tested separately."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def selection():
    path = Path(__file__).resolve().parents[3] / "scripts/recapture_best_n.py"
    spec = importlib.util.spec_from_file_location("recapture_best_n_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("value", [0, 1, 301, 600, 300.0, True])
def test_reject_invalid_or_oversized_video_budget(selection, value):
    with pytest.raises(ValueError):
        selection.budget(11509, value)


def test_recapture_limit_keeps_shorter_actual_inventory(selection):
    assert selection.MAX_FRAMES == 300
    assert selection.budget(11509, 300) == 300
    assert selection.budget(60, 300) == 60


@pytest.mark.parametrize("indices", [[4, 3], [3, 3], [-1, 3], [3, 11509], [True, 4], [4]])
def test_selected_indices_are_real_unique_and_chronological(selection, indices):
    with pytest.raises(ValueError):
        selection.validate_indices(indices, 11509, 300)


def test_valid_indices_keep_temporal_order(selection):
    selection.validate_indices(list(range(0, 6000, 20)), 11509, 300)
    with pytest.raises(ValueError):
        selection.validate_indices(list(range(301)), 11509, 300)


def test_export_is_original_resolution_and_same_native_jpeg_quality(selection, tmp_path):
    command = selection.extraction_command(
        tmp_path / "original.mp4", tmp_path / "select.ffscript", tmp_path
    )
    assert command[command.index("-q:v") + 1] == "2"
    assert command[command.index("-vsync") + 1] == "0"
    assert "-s" not in command and "-vf" not in command
    assert "scale" not in " ".join(command)
    assert command[-1].endswith(".jpg")
    assert "-n" in command and "-y" not in command
