"""Isolated stage execution: durable receipts, OS GPU locks and cgroup supervision.

The scheduler persists a claim before launch. A transient systemd service, not
the API/Celery process, owns all children. Recovery only releases a lease after
systemd confirms termination; a missing heartbeat alone is never sufficient.
This module deliberately does not discover/kill arbitrary CUDA processes.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

# This file also runs directly inside a transient service without the package
# installed. Keep its sibling policy import working in both invocation forms.
if __package__:
    from .stage4_policy import EXCLUDED_GPU_KEYS
    from .stage4_resources import job_memory_floor, query_gpus, unavailable_gpus
else:
    from stage4_policy import EXCLUDED_GPU_KEYS

    # The sibling probe is also used by this standalone transient-service entry.
    from stage4_resources import job_memory_floor, query_gpus, unavailable_gpus


def write_json(path: Path, value: dict):
    """Private atomic commit, including fsync for crash recovery."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def unit_name(token: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("invalid attempt token")
    return f"gsplat-stage4-{token}.service"


def lock_name(device: str) -> str:
    # GPU UUIDs preferred; physical numbers also supported in isolated tests.
    if not re.fullmatch(r"(?:[0-9]+|GPU-[a-zA-Z0-9-]+)", device):
        raise ValueError("invalid physical GPU identifier")
    return f"gpu-{device}.lock"


def execute(spec_path: Path) -> int:
    """Service child entrypoint. No shell, inherited lock FDs, bounded argv."""
    spec = json.loads(spec_path.read_text())
    token = spec["token"]
    unit_name(token)
    receipt = spec_path.parent / "receipt.json"
    base = {"token": token, "started": time.time(), "pid": os.getpid()}
    write_json(receipt, base | {"status": "starting"})
    try:
        with ExitStack() as stack:
            descriptors = []
            if spec["gpus"] and spec.get("compatibility_lock"):
                compatibility = Path(spec["compatibility_lock"])
                compatibility.parent.mkdir(parents=True, exist_ok=True)
                handle = stack.enter_context(compatibility.open("a"))
                # The legacy stage3 worker owns an exclusive whole-job lock;
                # stage4 stages share it with each other, never with stage3.
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
                descriptors.append(handle.fileno())
            lock_root = Path(spec["lock_root"])
            lock_root.mkdir(parents=True, exist_ok=True)
            for gpu in sorted(spec["gpus"]):
                if gpu in EXCLUDED_GPU_KEYS:
                    raise ValueError("GPU is excluded by the owner's instruction")
                stream = stack.enter_context((lock_root / lock_name(gpu)).open("a"))
                # Never wait while holding a partial gang. A conflicting old
                # worker/experiment must cause a visible resource conflict.
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                descriptors.append(stream.fileno())
            admission = spec.get("gpu_admission_policy")
            if admission is not None:
                if admission != "foreign-compute-free-v1":
                    raise ValueError("unknown GPU admission policy")
                try:
                    blocked = unavailable_gpus(
                        query_gpus(), set(spec["gpus"]), min_free_mib=job_memory_floor(spec["env"])
                    )
                    reason = "foreign_compute_or_insufficient_memory"
                except Exception:
                    blocked = set(spec["gpus"])
                    reason = "gpu_probe_unavailable"
                if blocked:
                    write_json(receipt, base | {
                        "status": "deferred", "admission_deferred": True,
                        "returncode": 75, "finished": time.time(), "reason": reason,
                    })
                    return 75  # No pipeline, CUDA work or processing timer started.
            environment = os.environ | spec["env"]
            environment.update(
                CUDA_DEVICE_ORDER="PCI_BUS_ID",
                CUDA_VISIBLE_DEVICES=",".join(spec["gpus"]),
                STAGE4_ATTEMPT_TOKEN=token,
            )
            if admission == "foreign-compute-free-v1":
                # Propagate to native GPU phases after CPU decoding/selection.
                environment["SPLAT_RUNTIME_GPU_GUARD"] = admission
            write_json(receipt, base | {"status": "running"})
            result = subprocess.run(
                spec["argv"], cwd=spec["cwd"], env=environment,
                pass_fds=tuple(descriptors), check=False,
            )
            code = result.returncode
        write_json(receipt, base | {
            "status": "finished", "returncode": code, "finished": time.time(),
        })
        return code if code >= 0 else 128 - code
    except Exception as error:
        write_json(receipt, base | {
            "status": "finished", "returncode": 125,
            "error": f"{type(error).__name__}: {error}", "finished": time.time(),
        })
        return 125


class SystemdStages:
    def __init__(self, root: Path, lock_root: Path, python: str = sys.executable):
        self.root = root.resolve()
        self.lock_root = lock_root.resolve()
        self.python = python
        self.root.mkdir(parents=True, exist_ok=True)

    def prepare(
        self, claim: dict, argv: list[str], cwd: Path, env: dict[str, str],
        *, compatibility_lock: Path | None = None, gpu_admission_policy: str | None = None,
    ):
        """Persist intent before starting anything; returns identity for DB."""
        token = claim["token"]
        name = unit_name(token)
        if not argv or any(not isinstance(arg, str) or "\0" in arg for arg in argv):
            raise ValueError("invalid stage command")
        if len(set(claim["gpus"])) != len(claim["gpus"]):
            raise ValueError("duplicate GPU")
        for gpu in claim["gpus"]:
            lock_name(gpu)
            if gpu in EXCLUDED_GPU_KEYS:
                raise ValueError("GPU is excluded by the owner's instruction")
        directory = self.root / token
        spec = {
            "token": token, "job_id": claim["job_id"], "stage": claim["stage"],
            "gpus": claim["gpus"], "argv": argv, "cwd": str(cwd.resolve()),
            "env": env, "lock_root": str(self.lock_root),
            "compatibility_lock": str(compatibility_lock) if compatibility_lock else None,
        }
        if gpu_admission_policy is not None:
            if gpu_admission_policy != "foreign-compute-free-v1":
                raise ValueError("unknown GPU admission policy")
            spec["gpu_admission_policy"] = gpu_admission_policy
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / "command.json"
        # Prepare is single-writer as well as idempotent after API/worker retry.
        with (directory / "intent.lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            if path.exists():
                if json.loads(path.read_text()) != spec:
                    raise ValueError("attempt token reused with a different command")
            else:
                write_json(path, spec)
        return {"unit": name, "token": token, "directory": str(directory)}

    def launch(self, identity: dict):
        """Ambiguous timeout raises, retaining leases. Reconcile before retrying."""
        directory = self._directory(identity)
        # A durable launch marker prevents spawning twice even after a timeout
        # or after systemd garbage-collects a completed transient unit.
        with (directory / "launch.lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            marker = directory / "launch.json"
            if marker.exists():
                return False
            write_json(marker, {"requested": time.time(), "unit": identity["unit"]})
            result = subprocess.run(
                ["systemd-run", "--user", f"--unit={identity['unit']}",
                 "--service-type=exec", "--property=KillMode=control-group",
                 "--property=TimeoutStopSec=30", "--property=SendSIGKILL=yes",
                 "--property=Restart=no", "--property=UMask=0077",
                 f"--property=StandardOutput=append:{directory / 'stage.log'}",
                 "--property=StandardError=inherit", self.python,
                 str(Path(__file__).resolve()), str(directory / "command.json")],
                capture_output=True, text=True, timeout=30, check=False,
            )
            write_json(directory / "launch-result.json", {
                "returncode": result.returncode, "stderr": result.stderr,
            })
            if result.returncode:
                raise RuntimeError(f"stage launch uncertain: {result.stderr.strip()}")
            return True

    def _directory(self, identity: dict) -> Path:
        token = identity["token"]
        if identity["unit"] != unit_name(token):
            raise ValueError("unit identity mismatch")
        directory = self.root / token
        if str(directory) != identity["directory"]:
            raise ValueError("attempt path mismatch")
        return directory

    def inspect(self, identity: dict) -> dict:
        directory = self._directory(identity)
        result = subprocess.run(
            ["systemctl", "--user", "show", identity["unit"],
             "--property=LoadState,ActiveState,SubState,Result,ExecMainStatus,ControlGroup"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        receipt_path = directory / "receipt.json"
        receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
        if receipt and receipt.get("token") != identity["token"]:
            raise ValueError("receipt token mismatch")
        if result.returncode or not fields:
            return {"exited": False, "state": "unknown", "receipt": receipt}
        gone = fields.get("LoadState") == "not-found"
        terminal = fields.get("ActiveState") in {"inactive", "failed"}
        # An uncreated unit looks exactly like a GC'd one. Without a receipt,
        # a launch-intent crash needs operator reconciliation, not lease reuse.
        exited = terminal and (not gone or bool(receipt))
        group = fields.get("ControlGroup", "")
        if group:
            relative = Path(group.lstrip("/"))
            if ".." in relative.parts:
                raise ValueError("invalid cgroup path")
            events = Path("/sys/fs/cgroup") / relative / "cgroup.events"
            try:
                if "populated 1" in events.read_text():
                    exited = False
            except FileNotFoundError:
                pass  # systemd removed an empty group
            except OSError:
                exited = False
        success = bool(
            exited and receipt and receipt.get("status") == "finished"
            and receipt.get("returncode") == 0
            and fields.get("Result", "success") == "success"
        )
        return {"exited": exited, "success": success, "receipt": receipt, "systemd": fields}

    def cancel(self, identity: dict):
        self._directory(identity)
        # Stop only this token's unit. Never pkill python or infer ownership
        # from a recycled PID. Caller still inspects before releasing leases.
        result = subprocess.run(
            ["systemctl", "--user", "stop", "--no-block", identity["unit"]],
            check=False, timeout=15, capture_output=True, text=True,
        )
        if result.returncode and not self.inspect(identity).get("exited"):
            raise RuntimeError(f"stage stop uncertain: {result.stderr.strip()}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("spec", type=Path)
    args = parser.parse_args()
    raise SystemExit(execute(args.spec))


if __name__ == "__main__":
    main()
