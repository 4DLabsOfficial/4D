import sqlite3
from pathlib import Path

import pytest

from gsplat_service import gpu_runtime as guard
from gsplat_service.stage4_resources import GPUState


@pytest.fixture
def env():
    return {guard.VARIABLE: guard.PROFILE, "GPU": "2", "CUDA_VISIBLE_DEVICES": "2",
            "STAGE4_ATTEMPT_TOKEN": "a" * 32, "JOB_ID": "job307"}


def test_only_exact_attempt_cgroup_is_owned(tmp_path, env):
    marker = "gsplat-stage4-" + "a" * 32 + ".service"
    root = "/user.slice/app.slice/" + marker
    (tmp_path / "self").mkdir()
    (tmp_path / "self/cgroup").write_text("0::" + root + "\n")
    groups = guard.owned_cgroup(env, proc=tmp_path)
    for pid, path, expected in [(1, root, True), (2, root + "/child", True),
                                (3, "/user.slice/app.slice/foreign.service", False),
                                (4, root + "-imposter", False), (5, "/", False)]:
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "cgroup").write_text("0::" + path + "\n")
        assert guard.owns_pid(pid, groups, proc=tmp_path) is expected
    assert not guard.owns_pid(999, groups, proc=tmp_path)
    (tmp_path / "self/cgroup").write_text("0::/user.slice\n")
    with pytest.raises(ValueError, match="outside"):
        guard.owned_cgroup(env, proc=tmp_path)


@pytest.mark.parametrize("token", ["", "../bad", "a" * 31, "z" * 32])
def test_invalid_attempt_never_whitelists_pids(env, token):
    env["STAGE4_ATTEMPT_TOKEN"] = token
    with pytest.raises(ValueError, match="identity"):
        guard.owned_cgroup(env)


def test_foreign_pid_blocks_even_one_mib_and_owned_parent_does_not_deadlock(env, monkeypatch):
    monkeypatch.setattr(guard, "query_gpus", lambda: [GPUState("2", "GPU-exact", 1000, frozenset({9}))])
    monkeypatch.setattr(guard, "owns_pid", lambda pid, groups: True)
    assert guard.blocked_reason(env, []) is None
    monkeypatch.setattr(guard, "owns_pid", lambda pid, groups: False)
    assert guard.blocked_reason(env, []) == "foreign_compute_pids=9"
    monkeypatch.setattr(guard, "query_gpus", lambda: [GPUState("2", "GPU-exact", 40400, frozenset({9}))])
    assert guard.blocked_reason(env, []) == "foreign_compute_pids=9"


@pytest.mark.parametrize("failure", ["probe", "missing", "memory"])
def test_probe_and_empty_card_memory_fail_closed(env, monkeypatch, failure):
    def query():
        if failure == "probe":
            raise OSError("NVML unavailable")
        return [] if failure == "missing" else [GPUState("2", "GPU-exact", 1000, frozenset())]
    monkeypatch.setattr(guard, "query_gpus", query)
    assert guard.blocked_reason(env, []) is not None


def test_foreign_wait_closes_actual_timing_record(env, monkeypatch, tmp_path):
    env["SPLAT_RUNTIME_TIMING_DB"] = str(tmp_path / "timing.db")
    monkeypatch.setattr(guard, "owned_cgroup", lambda e: [])
    reasons = iter(["foreign_compute_pids=77", "gpu_probe_unavailable", None])
    monkeypatch.setattr(guard, "blocked_reason", lambda e, g: next(reasons))
    monkeypatch.setattr(guard.time, "sleep", lambda _: None)
    guard.wait_for_gpu(env)
    with sqlite3.connect(env["SPLAT_RUNTIME_TIMING_DB"]) as db:
        rows = db.execute("SELECT job_id,phase,started,finished,owner_pid,owner_start FROM runtime_waits").fetchall()
    assert len(rows) == 1
    job, phase, start, finish, pid, owner = rows[0]
    assert job == "job307" and phase == "gpu" and finish >= start and pid > 0 and owner


def test_cancel_during_foreign_wait_closes_interval(env, monkeypatch, tmp_path):
    env["SPLAT_RUNTIME_TIMING_DB"] = str(tmp_path / "timing.db")
    monkeypatch.setattr(guard, "owned_cgroup", lambda e: [])
    monkeypatch.setattr(guard, "blocked_reason", lambda e, g: "foreign_compute_pids=77")
    def stop(_):
        raise SystemExit(143)
    monkeypatch.setattr(guard.time, "sleep", stop)
    with pytest.raises(SystemExit):
        guard.wait_for_gpu(env)
    with sqlite3.connect(env["SPLAT_RUNTIME_TIMING_DB"]) as db:
        assert db.execute("SELECT finished FROM runtime_waits").fetchone()[0] is not None


def test_old_jobs_unmodified_and_unknown_guard_rejected(monkeypatch):
    monkeypatch.setattr(guard, "owned_cgroup", lambda _: pytest.fail("legacy job was changed"))
    guard.wait_for_gpu({})
    with pytest.raises(ValueError, match="unknown"):
        guard.wait_for_gpu({guard.VARIABLE: "allow-foreign"})


@pytest.mark.parametrize("visible", ["1", "1,2", "GPU-unknown"])
def test_cannot_silently_select_another_card(env, visible):
    env["CUDA_VISIBLE_DEVICES"] = visible
    with pytest.raises(ValueError, match="exact"):
        guard.blocked_reason(env, [])


def test_stage_wrapper_propagates_phase_guard(tmp_path, monkeypatch):
    import sys

    from gsplat_service.stage4_process import SystemdStages, execute
    monkeypatch.setattr("gsplat_service.stage4_process.query_gpus",
                        lambda: [GPUState("2", "GPU-test", 40400, frozenset())])
    stages = SystemdStages(tmp_path / "attempts", tmp_path / "locks")
    claim = {"token": "a" * 32, "job_id": "307", "stage": "ooosplat", "gpus": ["2"]}
    identity = stages.prepare(claim, [sys.executable, "-c",
        "import os; assert os.environ['SPLAT_RUNTIME_GPU_GUARD']=='foreign-compute-free-v1'"],
        tmp_path, {}, gpu_admission_policy=guard.PROFILE)
    assert execute(Path(identity["directory"]) / "command.json") == 0


def test_foreign_arrives_during_cpu_admission_releases_slot_before_gpu_wait(env, monkeypatch):
    from contextlib import contextmanager
    held = []
    waits = []
    @contextmanager
    def slot(*args):
        held.append(True)
        try:
            yield
        finally:
            held.pop()
    monkeypatch.setattr(guard, "environment_slot", slot)
    monkeypatch.setattr(guard, "owned_cgroup", lambda e: [])
    reasons = iter(["foreign_compute_pids=77", None])
    monkeypatch.setattr(guard, "blocked_reason", lambda e, g: next(reasons))
    def wait(e):
        assert not held
        waits.append(True)
    monkeypatch.setattr(guard, "wait_for_gpu", wait)
    with guard.gpu_sfm_slot(env):
        assert held
    assert not held and len(waits) == 2
