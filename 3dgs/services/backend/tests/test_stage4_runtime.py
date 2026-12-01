import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from gsplat_service.stage4_process import SystemdStages, write_json
from gsplat_service.stage4_resources import GPUState, query_gpus, unavailable_gpus
from gsplat_service.stage4_runtime import StageCommand, StageCoordinator
from gsplat_service.stage4_scheduler import SchedulerStore, StageSpec


class FakeProcesses(SystemdStages):
    def __init__(self, root):
        super().__init__(root, root / "locks")
        self.states = {}
        self.stopped = []

    def launch(self, identity):
        path = self._directory(identity) / "launch.json"
        if path.exists():
            raise AssertionError("duplicate launch")
        write_json(path, {"requested": True})
        self.states[identity["token"]] = {"exited": False}

    def inspect(self, identity):
        return self.states[identity["token"]]

    def cancel(self, identity):
        self.stopped.append(identity["token"])


@pytest.fixture
def runtime(tmp_path):
    store = SchedulerStore(tmp_path / "db", {
        "worldmirror": ("4", "5"), "sfm": ("4", "5"), "gsplat": ("0", "1", "2", "3"),
        "render": tuple(map(str, range(6))),
    })
    manager = FakeProcesses(tmp_path / "attempts")
    coordinator = StageCoordinator(
        store, manager,
        lambda row: StageCommand([sys.executable, "-c", "pass"], tmp_path),
        lambda row: {"validated": row["stage"]}, lambda: set(),
    )
    return coordinator, store, manager


def test_runtime_parallel_stages_and_oldest_ready_delivery(runtime):
    coordinator, store, manager = runtime
    stages = [StageSpec("training", "gsplat", 4), StageSpec("render", "render", 1, ("training",))]
    store.submit("old", stages)
    store.submit("young", stages)
    first = coordinator.tick()["launched"]
    assert len(first) == 1 and first[0]["job_id"] == "old"
    manager.states[first[0]["token"]] = {"exited": True, "success": True}
    next_tick = coordinator.tick()
    assert next_tick["launched"][0]["stage"] == "render"
    assert next_tick["launched"][0]["job_id"] == "old"
    assert len(next_tick["launched"]) == 1  # old renderer holds GPU0, young needs four


def test_runtime_cancel_waits_for_actual_exit(runtime):
    coordinator, store, manager = runtime
    store.submit("a", [StageSpec("training", "gsplat", 4)])
    claim = coordinator.tick()["launched"][0]
    store.cancel("a")
    coordinator.tick()
    assert manager.stopped == [claim["token"]]
    assert len(store.snapshot()["leases"]) == 4
    manager.states[claim["token"]] = {"exited": True, "success": False}
    coordinator.tick()
    assert not store.snapshot()["leases"]
    assert store.snapshot()["stages"][0]["status"] == "cancelled"


def test_crash_before_identity_persistence_never_reruns(runtime):
    coordinator, store, _ = runtime
    store.submit("a", [StageSpec("training", "gsplat", 4)])
    store.claim()  # scheduler dies before it persisted any launch identity
    coordinator.tick()
    assert store.snapshot()["stages"][0]["status"] == "failed"
    assert not store.snapshot()["leases"]


def test_crash_after_identity_before_launch_recovers_once(runtime):
    coordinator, store, manager = runtime
    store.submit("a", [StageSpec("training", "gsplat", 4)])
    claim = store.claim()
    command = coordinator.command(claim)
    identity = manager.prepare(claim, command.argv, command.cwd, command.env)
    store.heartbeat(claim["job_id"], claim["stage"], claim["token"], identity)
    coordinator.tick()
    coordinator.tick()  # shouldn't attempt a second launch
    assert len(manager.states) == 1
    assert len(store.snapshot()["leases"]) == 4


def test_failed_output_validation_does_not_unlock_downstream(runtime):
    coordinator, store, manager = runtime
    store.submit("a", [StageSpec("wm", "worldmirror", 2), StageSpec("train", "gsplat", 4, ("wm",))])
    claim = coordinator.tick()["launched"][0]
    coordinator.validate = lambda row: {}
    manager.states[claim["token"]] = {"exited": True, "success": True}
    assert not coordinator.tick()["launched"]
    assert [s["status"] for s in store.snapshot()["stages"]] == ["failed", "waiting"]


def test_unknown_launch_outcome_retains_leases(runtime):
    coordinator, store, manager = runtime
    store.submit("a", [StageSpec("training", "gsplat", 4)])
    def uncertain(identity):
        write_json(Path(identity["directory"]) / "launch.json", {"requested": True})
        manager.states[identity["token"]] = {"exited": False}
        raise TimeoutError("lost response")
    manager.launch = uncertain
    assert coordinator.tick()["errors"]
    assert len(store.snapshot()["leases"]) == 4
    coordinator.tick()
    assert len(store.snapshot()["leases"]) == 4


@pytest.mark.parametrize("boundary", ["command", "prepare", "heartbeat"])
def test_known_prelaunch_failure_keeps_cause_and_releases_only_its_claim(runtime, boundary):
    coordinator, store, manager = runtime
    store.submit("a", [StageSpec("training", "gsplat", 4)])
    store.submit("b", [StageSpec("worldmirror", "worldmirror", 2)])

    def broken(*args, **kwargs):
        raise ValueError("test prelaunch validation failed")

    target = {"command": coordinator, "prepare": manager, "heartbeat": store}[boundary]
    with patch.object(target, boundary, side_effect=broken):
        report = coordinator.tick()
    state = store.snapshot()
    failed = next(r for r in state["stages"] if r["job_id"] == "a")
    assert failed["status"] == "failed"
    assert "test prelaunch validation failed" in failed["error"]
    assert "scheduler stopped" not in failed["error"]
    assert not state["leases"] and not manager.states
    assert report["errors"] and not report["launched"]
    # End this dispatch pass at the error boundary; synchronize job failure
    # before trying another stage. The unrelated job remains admitted/waiting.
    assert next(r for r in state["stages"] if r["job_id"] == "b")["status"] == "waiting"
    assert coordinator.tick()["launched"][0]["job_id"] == "b"


def test_resource_probe_failure_never_launches(runtime):
    coordinator, store, _ = runtime
    store.submit("a")
    def broken():
        raise OSError("driver unavailable")
    coordinator.unavailable = broken
    report = coordinator.tick()
    assert report["errors"] and not report["launched"]


def test_prelaunch_failure_with_unwritable_db_keeps_lease(runtime):
    coordinator, store, manager = runtime
    store.submit("a", [StageSpec("training", "gsplat", 4)])
    with patch.object(coordinator, "command", side_effect=ValueError("bad command")), \
         patch.object(store, "finish", side_effect=OSError("database unavailable")):
        report = coordinator.tick()
    assert len(report["errors"]) == 2
    assert len(store.snapshot()["leases"]) == 4
    assert not manager.states


def test_prelaunch_failure_cannot_release_replacement_generation(runtime):
    coordinator, store, manager = runtime
    store.submit("a", [StageSpec("training", "gsplat", 4)])
    replacement = {}

    def command(claim):
        assert store.finish("a", "training", claim["token"], process_exited=True,
                            error="prior attempt stopped")
        assert store.retry("a", "training")
        replacement.update(store.claim())
        raise ValueError("late original preparation failure")

    coordinator.command = command
    coordinator.tick()
    row = store.snapshot()["stages"][0]
    assert row["status"] == "running" and row["token"] == replacement["token"]
    assert len(store.snapshot()["leases"]) == 4 and not manager.states


def test_gpu_probe_blocks_foreign_idle_process_and_low_memory():
    devices = [GPUState("0", "GPU-zero", 40000, frozenset()),
               GPUState("1", "GPU-one", 40000, frozenset({123})),
               GPUState("2", "GPU-two", 20000, frozenset())]
    assert unavailable_gpus(devices, {"0", "1", "2", "3"}) == {"1", "2", "3"}
    assert unavailable_gpus(devices, {"GPU-one"}, explicitly_shared_pids=frozenset({123})) == set()


def test_gpu_probe_parses_nvidia_csv():
    outputs = ["0, GPU-zero, 40000\n1, GPU-one, 12345\n", "GPU-one, 321\nGPU-one, 432\n"]
    results = [subprocess.CompletedProcess([], 0, x) for x in outputs]
    with patch("subprocess.run", side_effect=results):
        states = query_gpus()
    assert states[1].pids == frozenset({321, 432})
    assert states[0].pids == frozenset() and states[1].free_mib == 12345
