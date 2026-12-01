"""Newly registered original frames retain their real source times."""

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def views():
    path = Path(__file__).resolve().parents[3] / "scripts/recapture_views.py"
    spec = importlib.util.spec_from_file_location("recapture_views_timing", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revived_old_frame_uses_saved_source_timeline_not_uniform_guess(views, tmp_path):
    base = {"views": [{"name": "registered.jpg", "timestamp": 5.2}], "duration": 12}
    target = tmp_path / "work/colmap/splatcapture-main-first/order.json"
    target.parent.mkdir(parents=True)
    target.write_text(
        json.dumps({"source_timestamps_seconds": {"registered.jpg": 5.21, "revived.jpg": 8.37}})
    )
    assert views.base_timestamps(base, tmp_path) == {"registered.jpg": 5.2, "revived.jpg": 8.37}


def test_complete_existing_timeline_does_not_require_legacy_receipt(views):
    base = {
        "views": [{"name": "a.jpg", "timestamp": 1.2}],
        "frame_timestamps": {"a.jpg": 1.2, "b.jpg": 3.7},
    }
    assert views.base_timestamps(base) == {"a.jpg": 1.2, "b.jpg": 3.7}


def test_no_fabricated_timestamps_when_original_order_receipt_missing(views, tmp_path):
    assert views.base_timestamps({"views": []}, tmp_path) == {}


@pytest.mark.parametrize("time", [-1, float("nan"), float("inf")])
def test_invalid_recovered_times_fail_explicitly(views, tmp_path, time):
    target = tmp_path / "work/colmap/splatcapture-main-first/order.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"source_timestamps_seconds": {"a.jpg": time}}))
    with pytest.raises(ValueError, match="invalid original frame timestamp"):
        views.base_timestamps({"views": []}, tmp_path)
