"""Opt-in real user-systemd tests; no GPU computation or production services."""

import json
import os
import sys
import time
import uuid
from pathlib import Path

import pytest

from gsplat_service.stage4_process import SystemdStages

pytestmark = pytest.mark.skipif(
    os.environ.get("STAGE4_SYSTEMD_TEST") != "1", reason="requires local user systemd"
)


def wait_until(predicate, seconds=40):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError("systemd test timed out")


def test_real_completion_recovery_and_cancel_entire_tree(tmp_path):
    manager = SystemdStages(tmp_path / "attempts", tmp_path / "dummy-locks")
    claim = {"token": uuid.uuid4().hex, "job_id": "integration", "stage": "test", "gpus": []}
    identity = manager.prepare(claim, [sys.executable, "-c", "print('completed')"], tmp_path, {})
    try:
        assert manager.launch(identity)
        restarted = SystemdStages(manager.root, manager.lock_root)
        assert not restarted.launch(identity)
        wait_until(lambda: restarted.inspect(identity).get("exited"))
        assert restarted.inspect(identity)["success"]
        assert "completed" in (Path(identity["directory"]) / "stage.log").read_text()
    finally:
        manager.cancel(identity)

    claim["token"] = uuid.uuid4().hex
    pid_file = tmp_path / "child.json"
    program = (
        "import subprocess,sys,time,json; from pathlib import Path; "
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(300)']); "
        f"Path({str(pid_file)!r}).write_text(json.dumps(p.pid)); time.sleep(300)"
    )
    identity = manager.prepare(claim, [sys.executable, "-c", program], tmp_path, {})
    try:
        manager.launch(identity)
        wait_until(pid_file.exists)
        pid = json.loads(pid_file.read_text())
        assert not manager.inspect(identity)["exited"]
        manager.cancel(identity)
        wait_until(lambda: manager.inspect(identity).get("exited"))
        assert not manager.inspect(identity)["success"]
        # A zombie awaiting init's reap is exited too, but never a live child.
        stat = Path(f"/proc/{pid}/stat")
        assert not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"
    finally:
        manager.cancel(identity)
