from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from gsplat_service.job_timing import read_job_timings, stage_timing
from gsplat_service.stage4_policy import SIX_GPU_POOLS
from gsplat_service.stage4_scheduler import SchedulerStore


def job(completed=180):
    return SimpleNamespace(
        id="timing-job", created_at=datetime.fromtimestamp(100, timezone.utc),
        completed_at=datetime.fromtimestamp(completed, timezone.utc) if completed else None,
    )


def row(start, end, status="completed", attempt=1):
    return dict(stage="prepare", started=start, finished=end, status=status, attempt=attempt)


def test_only_audited_never_launched_attempts_can_be_excluded():
    rows = [row(130, 150, attempt=2)]
    receipts = {("prepare", 1)}
    actual = stage_timing(job(), rows, now=500, never_launched=receipts)
    assert actual.processing_seconds == 20
    assert actual.waiting_seconds == 60
    assert stage_timing(job(), rows, now=500,
                        never_launched={("mapping", 1)}).processing_seconds is None
    assert stage_timing(job(), [row(130, 150, attempt=3)], now=500,
                        never_launched=receipts).processing_seconds is None


def test_receipts_are_read_only_scoped_and_optional(tmp_path):
    import sqlite3

    path = tmp_path / "queue.db"
    store = SchedulerStore(path, SIX_GPU_POOLS)
    store.submit("timing-job")
    with store.transaction() as db:
        db.execute("UPDATE stage_runs SET started=130,finished=150,status='completed',attempt=2 "
                   "WHERE job_id='timing-job' AND stage='prepare'")
    assert read_job_timings(path, [job()], now=180)["timing-job"].processing_seconds is None
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE timing_never_launched "
                   "(job_id TEXT,stage TEXT,attempt INTEGER,evidence_sha256 TEXT)")
        db.execute("INSERT INTO timing_never_launched VALUES ('other','prepare',1,'proof')")
    assert read_job_timings(path, [job()], now=180)["timing-job"].processing_seconds is None
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO timing_never_launched VALUES ('timing-job','prepare',1,'proof')")
    before = path.read_bytes()
    assert read_job_timings(path, [job()], now=180)["timing-job"].processing_seconds == 20
    assert path.read_bytes() == before


def test_union_excludes_queue_and_stage_gaps_and_overlap():
    result = stage_timing(job(), [row(110, 120), row(125, 150), row(130, 140)], now=500)
    assert result.processing_seconds == 35
    assert result.waiting_seconds == 45
    assert result.total_seconds == 80


def test_running_clock_and_waiting_clock():
    running = stage_timing(job(None), [row(110, None, "running"), row(115, 120)], now=130)
    assert running.processing_seconds == 20
    for now in (130, 160):
        waiting = stage_timing(job(None), [row(110, 120), row(None, None, "waiting")], now=now)
        assert waiting.processing_seconds == 10
        assert waiting.waiting_seconds == now - 110


@pytest.mark.parametrize("status", ["failed", "cancelled", "completed"])
def test_terminal_time_is_frozen(status):
    result = stage_timing(job(150), [row(110, 140, status)], now=900)
    assert result.processing_seconds == 30
    assert result.total_seconds == 50
    assert result.waiting_seconds == 20


@pytest.mark.parametrize("bad_row", [
    row(110, 120, attempt=2), row(110, None, "suspect"),
    row(110, None, "failed"), row(120, 110), row(float("nan"), 150),
])
def test_missing_history_never_fabricates_actual_time(bad_row):
    result = stage_timing(job(), [bad_row], now=500)
    assert result.processing_seconds is None
    assert result.waiting_seconds is None
    assert result.basis == "unavailable"


def test_cancelled_before_start_and_naive_utc():
    value = job()
    value.created_at = value.created_at.replace(tzinfo=None)
    result = stage_timing(value, [row(None, 150, "cancelled")], now=500)
    assert result.processing_seconds == 0
    assert result.waiting_seconds == 80


def test_read_only_snapshot_missing_db_and_existing_ledger(tmp_path):
    path = tmp_path / "queue.db"
    assert read_job_timings(path, [job()]) == {}
    assert not path.exists()
    store = SchedulerStore(path, SIX_GPU_POOLS)
    store.submit("timing-job")
    with store.transaction() as db:
        db.execute("UPDATE stage_runs SET started=110,finished=120,status='completed' "
                   "WHERE job_id='timing-job' AND stage='prepare'")
    before = store.snapshot()
    assert read_job_timings(path, [job()], now=180)["timing-job"].processing_seconds == 10
    assert store.snapshot() == before


def test_api_list_admin_detail_override_only_display_time(service, auth_headers):
    import json

    from gsplat_service.models import Job, Upload

    client, settings, _ = service
    project = settings.data_root / "timing-artifact"
    project.mkdir()
    summary = project / "summary.json"
    summary.write_text(json.dumps({"elapsed_seconds": 999, "algorithm": "test"}))
    original = summary.read_bytes()
    with client.app.state.session_factory() as session:
        session.add(Upload(id="timing-upload", owner="researcher", filename="clip.mp4",
                           size_bytes=100, extension=".mp4",
                           content_type="video/mp4", status="ready"))
        session.add(Job(id="timing-job", owner="researcher", upload_id="timing-upload",
                        preset="reconstruction", status="completed", stage="completed",
                        project_path=str(project), created_at=job().created_at,
                        completed_at=job().completed_at))
        session.commit()
    store = SchedulerStore(settings.data_root / "stage4" / "queue.db", SIX_GPU_POOLS)
    store.submit("timing-job")
    with store.transaction() as db:
        db.execute("UPDATE stage_runs SET started=110,finished=145,status='completed' "
                   "WHERE job_id='timing-job' AND stage='prepare'")
    for endpoint in ("/jobs", "/admin/jobs", "/jobs/timing-job"):
        response = client.get("/api/v1" + endpoint, headers=auth_headers)
        assert response.status_code == 200, response.text
        result = response.json()
        result = result[0] if isinstance(result, list) else result
        assert result["timing"]["processing_seconds"] == 35
        assert result["timing"]["waiting_seconds"] == 45
        assert result["result_summary"]["elapsed_seconds"] == 35
    assert summary.read_bytes() == original


@pytest.mark.parametrize("private_api", [False, True])
def test_private_experiment_ledger_is_used_without_production_queue_writes(
    service, auth_headers, monkeypatch, private_api
):
    import sqlite3

    from gsplat_service.models import Job, Upload
    from gsplat_service.ooosplat_experiment import ExperimentQueue

    client, settings, _ = service
    if private_api:
        monkeypatch.setenv("OOOSPLAT_QUEUE_NAMESPACE", "ooosplat-arc-multicamera")
    else:
        monkeypatch.delenv("OOOSPLAT_QUEUE_NAMESPACE", raising=False)
    job_id = "d" * 32
    with client.app.state.session_factory() as session:
        session.add(Upload(id="isolated-upload", owner="researcher", filename="images",
                           size_bytes=100, extension=".zip", content_type="application/zip",
                           status="ready"))
        session.add(Job(id=job_id, owner="researcher", upload_id="isolated-upload",
                        preset="reconstruction", status="completed", stage="completed",
                        created_at=job().created_at, completed_at=job().completed_at))
        session.commit()
    queue = ExperimentQueue(settings.data_root / "ooosplat-arc-multicamera/queue")
    queue.enqueue(job_id)
    with sqlite3.connect(queue.database) as db:
        db.execute("UPDATE stage_runs SET started=110,finished=140,status='completed' "
                   "WHERE job_id=?", (job_id,))
    response = client.get("/api/v1/jobs/" + job_id, headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["timing"]["processing_seconds"] == 30
    assert response.json()["timing"]["waiting_seconds"] == 50
    assert not (settings.data_root / "ooosplat-full/queue.db").exists()


def test_api_keeps_experiment_timing_after_variant_switch(service, auth_headers):
    from gsplat_service.models import Job, Upload

    client, settings, _ = service
    with client.app.state.session_factory() as session:
        session.add(Upload(id="experiment-upload", owner="researcher", filename="clip.mp4",
                           size_bytes=100, extension=".mp4",
                           content_type="video/mp4", status="ready"))
        session.add(Job(id="experiment-job", owner="researcher",
                        upload_id="experiment-upload", preset="reconstruction",
                        status="completed", stage="completed", created_at=job().created_at,
                        completed_at=job().completed_at))
        session.commit()
    store = SchedulerStore(settings.data_root / "stage6" / "queue.db", SIX_GPU_POOLS)
    store.submit("experiment-job")
    with store.transaction() as db:
        db.execute("UPDATE stage_runs SET started=115,finished=145,status='completed' "
                   "WHERE job_id='experiment-job' AND stage='prepare'")
    response = client.get("/api/v1/admin/jobs", headers=auth_headers)
    assert response.status_code == 200, response.text
    experiment = next(item for item in response.json() if item["id"] == "experiment-job")
    assert experiment["timing"]["processing_seconds"] == 30
    assert experiment["timing"]["waiting_seconds"] == 50
