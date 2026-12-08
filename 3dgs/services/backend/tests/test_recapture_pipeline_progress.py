"""Native liveness/progress stays truthful; no waiting-time fake progress."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def pipeline(monkeypatch):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "recapture_pipeline_progress", scripts / "recapture_pipeline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stage_start_zero_is_not_replaced_with_total_progress(pipeline):
    state = dict(stage="training", progress=75, stage_progress=0, message="native start")
    assert pipeline.progress_event(state) == ("training", 0, "native start")


def test_quiet_mapper_heartbeat_does_not_advance_the_percentage(pipeline):
    state = dict(stage="reconstructing", progress=45, stage_progress=None, message="")
    for _ in range(100):
        assert pipeline.progress_event(state) == ("colmap", 45, "Processing recapture")


def test_native_stage_updates_are_preserved(pipeline):
    state = dict(stage="exporting", progress=98, stage_progress=18.7, message="native export")
    assert pipeline.progress_event(state) == ("exporting", 18.7, "native export")
