import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from gsplat_service import runtime_phases
from gsplat_service.job_timing import read_job_timings, stage_timing
from gsplat_service.processing_phases import phase_boundaries, phase_breakdown
from gsplat_service.stage4_policy import SIX_GPU_POOLS
from gsplat_service.stage4_scheduler import SchedulerStore


def event(when, phase):
    return dict(created_at=when, kind="timing", message=phase)


@pytest.mark.parametrize(("sog_message", "upload_message"), [
    ("Compressing the mobile SOG model", "Uploading PLY, SOG, and the preview"),
    ("\u6b63\u5728\u538b\u7f29 SOG", "\u6b63\u5728\u4e0a\u4f20 PLY"),
])
def test_export_progress_understands_new_and_historical_events(sog_message, upload_message):
    rows = [
        dict(created_at=10, stage="exporting", message=sog_message),
        dict(created_at=20, stage="exporting", message=upload_message),
    ]
    assert phase_boundaries(rows) == [(10, "sog_conversion"), (20, "artifact_upload")]


def test_native_spans_override_coarse_cli_without_double_count():
    result = phase_breakdown([(10, 100)], [event(10, "feature_matching")], [
        dict(started=20, finished=40, phase="main_feature_matching"),
        dict(started=40, finished=60, phase="main_mapping_ba"),
        dict(started=70, finished=90, phase="neural_feature_matching"),
    ])
    assert {r["stage"]: r["processing_seconds"] for r in result} == {
        "feature_matching": 30, "main_feature_matching": 20,
        "main_mapping_ba": 20, "neural_feature_matching": 20}
    assert sum(r["processing_seconds"] for r in result) == 90


def test_native_interval_survives_missing_stdout_and_is_read_only(tmp_path, monkeypatch):
    path = tmp_path / "queue.db"
    store = SchedulerStore(path, SIX_GPU_POOLS)
    store.submit("timing-job")
    with store.transaction() as db:
        db.execute("UPDATE stage_runs SET started=110,finished=180,status='completed' WHERE job_id='timing-job' AND stage='prepare'")
    clock = iter([120, 150])
    monkeypatch.setattr(runtime_phases.time, "time", lambda: next(clock))
    with runtime_phases.measure("main_mapping_ba", {"SPLAT_RUNTIME_TIMING_DB": str(path), "JOB_ID": "timing-job"}):
        pass  # No stdout protocol at all.
    job = SimpleNamespace(id="timing-job", created_at=datetime.fromtimestamp(100, timezone.utc),
                          completed_at=datetime.fromtimestamp(180, timezone.utc))
    before = path.read_bytes()
    result = read_job_timings(path, [job], now=200,
        events_by_job={job.id: [event(110, "feature_matching")]})[job.id]
    assert path.read_bytes() == before
    assert result.processing_seconds == 70
    assert {r.stage: r.processing_seconds for r in result.stages} == {
        "feature_matching": 40, "main_mapping_ba": 30}


def test_gpu_wait_is_subtracted_from_native_phase_too():
    job = SimpleNamespace(id="timing-job", created_at=datetime.fromtimestamp(100, timezone.utc),
                          completed_at=datetime.fromtimestamp(200, timezone.utc))
    result = stage_timing(job, [dict(stage="ooosplat", attempt=1, status="completed", started=110, finished=200)],
        now=250, events=[event(110, "feature_matching")], waits=[dict(started=140, finished=160)],
        phases=[dict(started=120, finished=180, phase="image_retrieval")])
    assert result.processing_seconds == 70 and result.waiting_seconds == 30
    assert {r.stage: r.processing_seconds for r in result.stages} == {"feature_matching": 30, "image_retrieval": 40}


def test_recorder_exception_closes_only_its_own_job(tmp_path):
    path = tmp_path / "timing.db"
    env = {"SPLAT_RUNTIME_TIMING_DB": str(path), "JOB_ID": "307"}
    with pytest.raises(RuntimeError):
        with runtime_phases.measure("image_retrieval", env):
            raise RuntimeError("native failed")
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT job_id,phase,started,finished FROM runtime_phases").fetchall()
    assert len(rows) == 1 and rows[0][:2] == ("307", "image_retrieval") and rows[0][3] >= rows[0][2]


def test_no_invented_end_for_orphan_phase():
    job = SimpleNamespace(id="timing-job", created_at=datetime.fromtimestamp(100, timezone.utc),
                          completed_at=datetime.fromtimestamp(200, timezone.utc))
    result = stage_timing(job, [dict(stage="ooosplat", attempt=1, status="completed", started=110, finished=200)],
        now=250, events=[event(110, "feature_matching")],
        phases=[dict(started=120, finished=None, phase="image_retrieval", owner_alive=False)])
    assert result.processing_seconds == 90 and result.stages == []


def test_running_phase_uses_now_but_never_adds_queue_time():
    job = SimpleNamespace(id="timing-job", created_at=datetime.fromtimestamp(100, timezone.utc), completed_at=None,
                          status="running", stage="colmap")
    result = stage_timing(job, [dict(stage="ooosplat", attempt=1, status="running", started=110, finished=None)],
        now=150, events=[event(110, "feature_matching")],
        phases=[dict(started=120, finished=None, phase="image_retrieval", owner_alive=True)])
    assert result.processing_seconds == 40 and result.waiting_seconds == 10
    assert {r.stage: r.processing_seconds for r in result.stages} == {"feature_matching": 10, "image_retrieval": 30}
    assert result.current_phase.stage == "image_retrieval"
    assert result.current_phase.label == result.stages[-1].label


@pytest.mark.parametrize(("status", "stage", "waiting", "owner_alive"), [
    ("queued", "queued", False, True),
    ("running", "colmap", True, True),
    ("running", "training", False, True),
    ("running", "colmap", False, False),
])
def test_do_not_show_stale_active_native_phase(status, stage, waiting, owner_alive):
    job = SimpleNamespace(id="timing-job", created_at=datetime.fromtimestamp(100, timezone.utc),
                          completed_at=None, status=status, stage=stage)
    result = stage_timing(job, [dict(stage="ooosplat", attempt=1, status="running", started=110, finished=None)],
        now=150, events=[event(110, "feature_matching")],
        waits=[dict(started=140, finished=None, owner_alive=True)] if waiting else [],
        phases=[dict(started=120, finished=None, phase="image_retrieval", owner_alive=owner_alive)])
    assert result.current_phase is None


def test_native_phase_disabled_without_job_context(tmp_path):
    path = tmp_path / "not-created.db"
    with runtime_phases.measure("image_retrieval", {"SPLAT_RUNTIME_TIMING_DB": str(path)}):
        pass
    assert not path.exists()
    with pytest.raises(ValueError):
        runtime_phases.PhaseRecorder({}).switch("guessed-phase")


def test_nested_phase_latest_start_wins_and_total_is_union():
    result = phase_breakdown([(10, 50)], [], [dict(started=10, finished=50, phase="main_feature_matching"),
        dict(started=20, finished=30, phase="main_match_rescue")])
    assert {r["stage"]: r["processing_seconds"] for r in result} == {"main_feature_matching": 30, "main_match_rescue": 10}
