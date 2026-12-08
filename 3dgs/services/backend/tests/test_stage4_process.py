import fcntl
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from gsplat_service.stage4_process import SystemdStages, execute, write_json


@pytest.fixture
def stage(tmp_path):
    manager = SystemdStages(tmp_path / "attempts", tmp_path / "locks")
    claim = {"token": "a" * 32, "job_id": "example", "stage": "training", "gpus": ["0", "1"]}
    return manager, claim, tmp_path


def prepare(stage, program="pass"):
    manager, claim, root = stage
    return manager.prepare(claim, [sys.executable, "-c", program], root, {})


def test_real_child_environment_and_atomic_receipt(stage):
    identity = prepare(stage, "import os; assert os.environ['CUDA_VISIBLE_DEVICES'] == '0,1'")
    path = Path(identity["directory"])
    assert execute(path / "command.json") == 0
    assert json.loads((path / "receipt.json").read_text())["returncode"] == 0
    assert (path / "command.json").stat().st_mode & 0o777 == 0o600


def test_conflicting_gpu_does_not_launch_or_keep_partial_gang(stage):
    identity = prepare(stage, "raise AssertionError('must never run')")
    manager, _, _ = stage
    manager.lock_root.mkdir()
    with (manager.lock_root / "gpu-1.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert execute(Path(identity["directory"]) / "command.json") == 125
        with (manager.lock_root / "gpu-0.lock").open("a") as released:
            fcntl.flock(released, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_prepare_idempotence_and_token_fencing(stage):
    identity = prepare(stage)
    assert prepare(stage) == identity
    with pytest.raises(ValueError, match="different command"):
        prepare(stage, "print('changed')")
    stage[1]["token"] = "../../escape"
    with pytest.raises(ValueError, match="token"):
        prepare(stage)


@pytest.mark.parametrize("gpu", ["6", "7", "GPU-bcec7d91-8be8-7dce-b757-4800f8762133"])
def test_excluded_gpu_rejected_before_any_process_launch(stage, gpu, monkeypatch):
    monkeypatch.setattr("gsplat_service.stage4_process.EXCLUDED_GPU_KEYS", frozenset({gpu}))
    stage[1]["gpus"] = [gpu]
    with pytest.raises(ValueError, match="excluded"):
        prepare(stage)


@pytest.mark.parametrize("gpu", ["6", "7"])
def test_authorized_card_reaches_real_child_with_same_lease(stage, gpu, monkeypatch):
    from gsplat_service.stage4_resources import GPUState
    manager, claim, root = stage
    claim["gpus"] = [gpu]
    monkeypatch.setattr("gsplat_service.stage4_process.query_gpus",
                        lambda: [GPUState(gpu, "GPU-test", 40000, frozenset())])
    identity = manager.prepare(claim, [sys.executable, "-c",
        f"import os; assert os.environ['CUDA_VISIBLE_DEVICES'] == '{gpu}'"], root, {},
        gpu_admission_policy="foreign-compute-free-v1")
    assert execute(Path(identity["directory"]) / "command.json") == 0


@pytest.mark.parametrize("failure", ["foreign", "memory", "missing", "probe"])
def test_last_moment_admission_recheck_defers_without_running_child(stage, monkeypatch, failure):
    from gsplat_service.stage4_resources import GPUState
    manager, claim, root = stage
    def probe():
        if failure == "probe":
            raise subprocess.TimeoutExpired("nvidia-smi", 15)
        return [GPUState(g, f"GPU-{g}", 1000 if failure == "memory" else 40000,
                         frozenset({123}) if failure == "foreign" else frozenset())
                for g in claim["gpus"] if failure != "missing"]
    monkeypatch.setattr("gsplat_service.stage4_process.query_gpus", probe)
    marker = root / "must-not-start"
    identity = manager.prepare(claim, [sys.executable, "-c",
        f"from pathlib import Path; Path({str(marker)!r}).touch()"], root, {},
        gpu_admission_policy="foreign-compute-free-v1")
    directory = Path(identity["directory"])
    assert execute(directory / "command.json") == 75
    receipt = json.loads((directory / "receipt.json").read_text())
    assert receipt["admission_deferred"] and receipt["status"] == "deferred"
    assert not marker.exists()
    for gpu in claim["gpus"]:
        with (manager.lock_root / f"gpu-{gpu}.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_launch_timeout_never_blindly_relaunches(stage):
    identity = prepare(stage)
    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("systemd-run", 30)) as run:
        with pytest.raises(subprocess.TimeoutExpired):
            stage[0].launch(identity)
        assert stage[0].launch(identity) is False
        assert run.call_count == 1


def inspect(stage, fields, receipt=None, returncode=0):
    identity = prepare(stage)
    if receipt:
        write_json(Path(identity["directory"]) / "receipt.json", {
            "token": identity["token"], **receipt,
        })
    result = subprocess.CompletedProcess([], returncode, fields, "")
    with patch("subprocess.run", return_value=result):
        return stage[0].inspect(identity)


def test_missing_unit_without_receipt_is_not_proof_of_exit(stage):
    state = inspect(stage, "LoadState=not-found\nActiveState=inactive\n")
    assert not state["exited"]


def test_live_unit_never_released_even_with_finished_receipt(stage):
    state = inspect(stage, "LoadState=loaded\nActiveState=deactivating\n", {
        "status": "finished", "returncode": 0,
    })
    assert not state["exited"] and not state["success"]


def test_confirmed_oom_exit_releases_but_is_not_success(stage):
    state = inspect(stage, "LoadState=loaded\nActiveState=failed\nResult=oom-kill\n")
    assert state["exited"] and not state["success"]


def test_garbage_collected_success_requires_receipt(stage):
    state = inspect(stage, "LoadState=not-found\nActiveState=inactive\n", {
        "status": "finished", "returncode": 0,
    })
    assert state["exited"] and state["success"]


def test_bus_unavailable_is_fail_closed(stage):
    state = inspect(stage, "", returncode=1)
    assert not state["exited"]


def test_cancel_targets_only_own_token_unit(stage):
    identity = prepare(stage)
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
        stage[0].cancel(identity)
        assert run.call_args.args[0] == [
            "systemctl", "--user", "stop", "--no-block", identity["unit"],
        ]
