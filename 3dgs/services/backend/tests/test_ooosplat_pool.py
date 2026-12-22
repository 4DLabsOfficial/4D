import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from gsplat_service.database import create_session_factory, initialize_database
from gsplat_service.models import Job
from gsplat_service.ooosplat_pool import WholeJobPool, defer_queued, gpu_list, run_task


class Stages:
    def __init__(self):
        self.launched, self.states = [], {}

    def prepare(self, claim, argv, cwd, env, **kwargs):
        identity = {"token": claim["token"], "unit": claim["token"]}
        self.states[identity["token"]] = {"exited": False}
        self.launched.append((claim, argv, env, kwargs))
        return identity

    def launch(self, identity):
        return True

    def inspect(self, identity):
        return self.states[identity["token"]]


@pytest.fixture
def pool(tmp_path):
    settings = SimpleNamespace(data_root=tmp_path, stage4_min_free_gpu_mib=32768, scene_gpu_lock_file=tmp_path / "compat.lock")
    engine = create_engine("sqlite://")
    initialize_database(engine)
    factory = create_session_factory(engine)
    stages = Stages()
    pool = WholeJobPool(settings, factory, tmp_path, list(range(6)), stages=stages)
    pool.available = lambda gpu: True
    return pool


def submit(pool, count):
    ids = [f"{i + 1:032x}" for i in range(count)]
    with pool.factory() as session:
        for job_id in ids:
            session.add(
                Job(
                    id=job_id,
                    upload_id="test-upload",
                    owner="test",
                    preset="reconstruction",
                    orientation="auto",
                    status="queued",
                    stage="queued",
                )
            )
            pool.queue.enqueue(job_id)
        session.commit()
    return ids


def test_six_different_cards_fifo_and_seventh_waits(pool):
    ids = submit(pool, 7)
    pool.tick()
    launched = pool.stages.launched
    assert [row[0]["job_id"] for row in launched] == ids[:6]
    assert [row[0]["gpus"] for row in launched] == [[str(g)] for g in range(6)]
    assert all(row[2]["GPU"] == row[0]["gpus"][0] for row in launched)
    assert all("OOOSPLAT_MATCHING_GPU_POOL" not in row[2] for row in launched)
    assert all("OOOSPLAT_GPU_LOCK_ROOT" not in row[2] for row in launched)
    assert all("OOOSPLAT_CLAIMS_ROOT" not in row[2] for row in launched)
    assert all("OOOSPLAT_RESERVATION_LOCK" not in row[2] for row in launched)
    assert all("task" in row[1] for row in launched)
    pool.tick()
    assert len(launched) == 6
    claim = launched[0][0]
    pool.stages.states[claim["token"]] = {"exited": True, "success": False}
    pool.tick()
    assert launched[-1][0]["job_id"] == ids[6]
    assert launched[-1][0]["gpus"] == ["0"]
    with pool.factory() as session:
        assert session.get(Job, ids[0]).status == "failed"


def test_restart_retains_live_claim_and_does_not_fail_running_job(pool):
    ids = submit(pool, 2)
    pool.tick()
    with pool.factory() as session:
        session.get(Job, ids[0]).status = "running"
        session.commit()
    recovered = WholeJobPool(
        pool.settings, pool.factory, pool.repo, pool.devices, stages=pool.stages
    )
    recovered.available = lambda gpu: True
    recovered.tick()
    assert len(pool.stages.launched) == 2
    with pool.factory() as session:
        assert session.get(Job, ids[0]).status == "running"


def test_geometry_python_override_reaches_systemd_task(pool, monkeypatch):
    python = "/data1/3dgs/helper/bin/python"
    monkeypatch.setenv("OOOSPLAT_VIDEO_GEOMETRY_PYTHON", python)
    submit(pool, 1)
    pool.tick()
    assert pool.stages.launched[0][2]["OOOSPLAT_VIDEO_GEOMETRY_PYTHON"] == python


def test_runtime_optimization_choices_reach_actual_durable_task(pool, monkeypatch):
    values = {"GSPLAT_SOURCE_REUSE_ENABLED": "true",
              "GSPLAT_RUNTIME_RESOURCE_LIMITS_ENABLED": "true",
              "GSPLAT_RUNTIME_DOWNLOAD_SLOTS": "2", "GSPLAT_RUNTIME_SFM_SLOTS": "2",
              "OOOSPLAT_FEATURE_REUSE_PROFILE": "gpu-lru-exact-v1"}
    values['OOOSPLAT_LOCAL_BA_PROFILE']='caspar-local-v1'
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    submit(pool, 1); pool.tick()
    assert all(pool.stages.launched[0][2][key] == value for key, value in values.items())


def test_absent_geometry_override_preserves_worktree_default(pool, monkeypatch):
    monkeypatch.delenv("OOOSPLAT_VIDEO_GEOMETRY_PYTHON", raising=False)
    submit(pool, 1)
    pool.tick()
    assert "OOOSPLAT_VIDEO_GEOMETRY_PYTHON" not in pool.stages.launched[0][2]


def test_capacity_overrides_reach_actual_task(pool, monkeypatch):
    monkeypatch.setenv("OOOSPLAT_MAIN_MAP_IMAGES", "5000")
    monkeypatch.setenv("OOOSPLAT_BALANCED_MAX_SPLATS", "5000000")
    submit(pool, 1)
    pool.tick()
    actual = pool.stages.launched[0][2]
    assert actual["OOOSPLAT_MAIN_MAP_IMAGES"] == "5000"
    assert actual["OOOSPLAT_BALANCED_MAX_SPLATS"] == "5000000"


def test_default_tasks_do_not_receive_capacity_overrides(pool, monkeypatch):
    monkeypatch.delenv("OOOSPLAT_MAIN_MAP_IMAGES", raising=False)
    monkeypatch.delenv("OOOSPLAT_BALANCED_MAX_SPLATS", raising=False)
    submit(pool, 1)
    pool.tick()
    actual = pool.stages.launched[0][2]
    assert "OOOSPLAT_MAIN_MAP_IMAGES" not in actual
    assert "OOOSPLAT_BALANCED_MAX_SPLATS" not in actual


def test_production_bestn_runtime_reaches_every_actual_task(pool, monkeypatch):
    overrides = {
        "OOOSPLAT_DYNAMIC_FRAME_PROFILE": "sharp-frames-best-n-2000-v1",
        "OOOSPLAT_DYNAMIC_CLI_SHA256": "a" * 64,
        "OOOSPLAT_CLI": "/data1/verified/cli",
        "OOOSPLAT_LIGHTGLUE_PROFILE": "same-sift-verified-rescue-v1",
        "OOOSPLAT_LIGHTGLUE_RUNTIME": "/data1/verified/lightglue",
        "OOOSPLAT_LIGHTGLUE_PYTHON": "/data1/helper/bin/python",
        "OOOSPLAT_MAIN_MAP_MATCHING_PROFILE": "exhaustive-then-sequential-v1",
    }
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OOOSPLAT_DYNAMIC_FRAME_PLAN", "/stale/previous-job.json")
    submit(pool, 6)
    pool.tick()
    assert len(pool.stages.launched) == 6
    for _, _, actual, _ in pool.stages.launched:
        assert all(actual[key] == value for key, value in overrides.items())
        assert "OOOSPLAT_DYNAMIC_FRAME_PLAN" not in actual


def test_absent_bestn_runtime_preserves_existing_pool_defaults(pool, monkeypatch):
    variables = ("OOOSPLAT_DYNAMIC_FRAME_PROFILE", "OOOSPLAT_DYNAMIC_CLI_SHA256",
                 "OOOSPLAT_CLI", "OOOSPLAT_LIGHTGLUE_PROFILE",
                 "OOOSPLAT_LIGHTGLUE_RUNTIME", "OOOSPLAT_LIGHTGLUE_PYTHON")
    for key in variables:
        monkeypatch.delenv(key, raising=False)
    submit(pool, 1)
    pool.tick()
    assert all(key not in pool.stages.launched[0][2] for key in variables)


def test_no_cards_available_keeps_fifo_and_waiting_time_zero(pool):
    ids = submit(pool, 2)
    pool.available = lambda gpu: False
    pool.tick()
    assert not pool.stages.launched
    import sqlite3

    with sqlite3.connect(pool.queue.database) as db:
        assert all(row[0] is None for row in db.execute("SELECT started FROM stage_runs"))
    pool.available = lambda gpu: gpu == 3
    pool.tick()
    assert pool.stages.launched[0][0]["job_id"] == ids[0]
    assert pool.stages.launched[0][0]["gpus"] == ["3"]


def test_drain_keeps_running_preserves_fifo_and_admits_to_deferred(pool):
    ids = submit(pool, 2)
    with pool.factory() as session:
        session.get(Job, ids[0]).status = "running"
        session.commit()
    original = pool.queue.pending()
    defer_queued(pool.settings, pool.factory)
    assert (pool.queue.root / f"{ids[0]}.json").exists()
    assert not (pool.queue.root / f"{ids[1]}.json").exists()
    assert pool.queue.pending() == original
    pool.queue.enqueue("f" * 32)
    pool.queue.enqueue(ids[1])
    assert (pool.queue.root / "deferred" / ("f" * 32 + ".json")).exists()
    assert [row["job_id"] for row in pool.queue.pending()] == ids + ["f" * 32]
    pool.tick()
    assert not pool.stages.launched


def test_terminal_cancelled_before_execution_never_trains(pool):
    ids = submit(pool, 1)
    with pool.factory() as session:
        session.get(Job, ids[0]).status = "cancelled"
        session.commit()
    assert run_task(pool.settings, pool.factory, ids[0]) == 0
    pool.tick()
    assert not pool.stages.launched


def test_claim_is_persisted_before_uncertain_launch(pool):
    ids = submit(pool, 1)

    def uncertain(identity):
        path = pool.root / f"{ids[0]}.json"
        assert json.loads(path.read_text())["identity"] == identity
        raise TimeoutError("launch uncertain")

    pool.stages.launch = uncertain
    with pytest.raises(TimeoutError):
        pool.tick()
    pool.tick()
    assert len(pool.stages.launched) == 1


@pytest.mark.parametrize("devices", ["8", "9", "0,8", "0,0", "-1", ""])
def test_forbidden_or_duplicate_cards_rejected(devices):
    with pytest.raises(ValueError):
        gpu_list(devices)


@pytest.mark.parametrize("devices", ["6", "7", "0,6", "0,1,2,3,4,5,6,7"])
def test_all_eight_authorized_cards_accepted(devices):
    assert gpu_list(devices) == list(map(int, devices.split(",")))


def test_eight_cards_fifo_and_ninth_waits(pool):
    pool.devices = list(range(8))
    ids = submit(pool, 9)
    pool.tick()
    assert [r[0]["job_id"] for r in pool.stages.launched] == ids[:8]
    assert [r[0]["gpus"] for r in pool.stages.launched] == [[str(g)] for g in range(8)]
    assert all(r[3]["gpu_admission_policy"] == "foreign-compute-free-v1" for r in pool.stages.launched)
    pool.tick()
    assert len(pool.stages.launched) == 8


@pytest.mark.parametrize("pids,free,expected", [
    (frozenset(), 40000, True), (frozenset({123}), 40000, False),
    (frozenset({123}), 40959, False), (frozenset(), 32767, False),
    (frozenset(), 32768, True),
])
def test_admission_rejects_any_foreign_compute_even_with_nearly_all_vram_free(pool, monkeypatch, pids, free, expected):
    from gsplat_service.stage4_resources import GPUState
    monkeypatch.setattr("gsplat_service.ooosplat_pool.query_gpus",
                        lambda: [GPUState("7", "GPU-seven", free, pids)])
    assert WholeJobPool.available(pool, 7) is expected


def test_unknown_card_or_failed_probe_never_launches(pool, monkeypatch):
    import subprocess
    monkeypatch.setattr("gsplat_service.ooosplat_pool.query_gpus", lambda: [])
    assert not WholeJobPool.available(pool, 7)
    def failure():
        raise subprocess.TimeoutExpired("nvidia-smi", 15)
    monkeypatch.setattr("gsplat_service.ooosplat_pool.query_gpus", failure)
    pool.available = lambda gpu: WholeJobPool.available(pool, gpu)
    submit(pool, 1)
    with pytest.raises(subprocess.TimeoutExpired):
        pool.tick()
    assert not pool.stages.launched


def test_launch_time_foreign_process_race_preserves_same_fifo_job_without_starting_time(pool):
    import sqlite3
    ids = submit(pool, 2)
    pool.devices = [7]
    pool.tick()
    first = pool.stages.launched[0][0]
    pool.stages.states[first["token"]] = {
        "exited": True, "success": False,
        "receipt": {"admission_deferred": True, "status": "deferred", "returncode": 75},
    }
    pool.available = lambda gpu: False
    pool.tick()
    assert not (pool.root / f"{ids[0]}.json").exists()
    assert len(list((pool.root / "deferred").glob("*.json"))) == 1
    with pool.factory() as session:
        assert session.get(Job, ids[0]).status == "queued"
        assert session.get(Job, ids[0]).started_at is None
    with sqlite3.connect(pool.queue.database) as db:
        assert db.execute("SELECT started FROM stage_runs WHERE job_id=?", (ids[0],)).fetchone()[0] is None
    pool.available = lambda gpu: True
    pool.tick()
    assert pool.stages.launched[-1][0]["job_id"] == ids[0]
    assert pool.stages.launched[-1][0]["token"] != first["token"]
    assert len(pool.stages.launched) == 2


def test_crash_after_deferred_receipt_before_archive_recovers_fifo(pool, monkeypatch):
    ids = submit(pool, 1)
    pool.devices = [7]
    pool.tick()
    first = pool.stages.launched[0][0]
    pool.stages.states[first["token"]] = {
        "exited": True, "success": False,
        "receipt": {"admission_deferred": True, "status": "deferred", "returncode": 75},
    }
    original = pool._archive_deferred
    def interrupted(path, claim):
        raise OSError("simulated interrupted rename")
    monkeypatch.setattr(pool, "_archive_deferred", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        pool.tick()
    monkeypatch.setattr(pool, "_archive_deferred", original)
    pool.tick()
    assert pool.stages.launched[-1][0]["job_id"] == ids[0]
    assert len(pool.stages.launched) == 2
    assert len(list((pool.root / "deferred").glob("*.json"))) == 1


def test_export_repair_reuses_outputs_and_keeps_failure_event(pool, monkeypatch):
    import sqlite3

    from gsplat_service import ooosplat_export_repair as module

    job_id = submit(pool, 1)[0]
    with pool.factory() as session:
        job = session.get(Job, job_id)
        job.status = "failed"
        job.error_message = "SOG input/output must share an existing results directory"
        session.commit()
    folder = pool.settings.data_root / "jobs" / job_id
    for relative in ("results/model.ply", "results/trajectory_color.mp4", "summary.json"):
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"unchanged-original-output")
    calls = []

    class PublishOnly:
        def __init__(self, settings, factory, preset_override):
            self.preset_override = preset_override

        def _publish_artifacts(self, job, directory, preset_name, preset):
            calls.append((job, directory, preset_name, preset))

    pool.settings.worker_gpu_id = 0
    monkeypatch.setenv("STAGE4_ATTEMPT_TOKEN", "a" * 32)
    monkeypatch.setattr(module, "PipelineRunner", PublishOnly)
    result = module.repair(pool.settings, pool.factory, job_id)
    assert result == {"job_id": job_id, "status": "completed", "retrained": False}
    assert len(calls) == 1
    assert (folder / "results/model.ply").read_bytes() == b"unchanged-original-output"
    with pool.factory() as session:
        job = session.get(Job, job_id)
        assert job.status == "completed" and job.progress == 100
    with sqlite3.connect(pool.queue.database) as db:
        row = db.execute("SELECT status,started,finished FROM processing_segments").fetchone()
        assert row[0] == "completed" and row[2] >= row[1]
    with pytest.raises(ValueError, match="not the known"):
        module.repair(pool.settings, pool.factory, job_id)


def test_repair_timing_excludes_idle_gap(pool):
    import sqlite3
    from datetime import datetime, timezone

    from gsplat_service.job_timing import read_job_timings

    job_id = submit(pool, 1)[0]
    job = SimpleNamespace(
        id=job_id,
        created_at=datetime.fromtimestamp(100, timezone.utc),
        completed_at=datetime.fromtimestamp(500, timezone.utc),
    )
    with sqlite3.connect(pool.queue.database) as db:
        db.execute(
            "UPDATE stage_runs SET status='failed',started=110,finished=200 WHERE job_id=?",
            (job_id,),
        )
        db.execute(
            "CREATE TABLE processing_segments (job_id TEXT, stage TEXT, status TEXT, "
            "attempt INTEGER, started REAL, finished REAL)"
        )
        db.execute(
            "INSERT INTO processing_segments VALUES (?, 'export_repair', 'completed', 1, 400, 500)",
            (job_id,),
        )
    result = read_job_timings(pool.queue.database, [job], now=500)[job_id]
    assert result.processing_seconds == 190
    assert result.waiting_seconds == 210
