"""Single-writer bridge from durable GPU claims to isolated systemd processes.

API admission, stage command construction, output validation and GPU probing
are injected boundaries. In particular a zero exit code is not itself proof
that a model is ready for publication.
"""

from __future__ import annotations

import fcntl
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .stage4_process import SystemdStages
from .stage4_scheduler import SchedulerStore


@dataclass(frozen=True)
class StageCommand:
    argv: list[str]
    cwd: Path
    env: dict[str, str] = field(default_factory=dict)
    compatibility_lock: Path | None = None


class StageCoordinator:
    def __init__(
        self,
        store: SchedulerStore,
        processes: SystemdStages,
        command: Callable[[dict], StageCommand],
        validate: Callable[[dict], dict],
        unavailable: Callable[[], set[str]],
        synchronize: Callable[[], None] | None = None,
        blocked_runs: Callable[[], set[tuple]] | None = None,
    ):
        self.store = store
        self.processes = processes
        self.command = command
        self.validate = validate
        self.unavailable = unavailable
        self.synchronize = synchronize or (lambda: None)
        self.blocked_runs = blocked_runs or (lambda: set())

    def tick(self, max_launches: int = 8) -> dict:
        # This lock is scheduler leadership, not a whole-job GPU lock. Worker
        # restart does not affect the independent systemd children.
        with self.store.path.with_suffix(".leader.lock").open("a") as leader:
            try:
                fcntl.flock(leader, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"leader": False, "launched": [], "errors": []}
            report = {"leader": True, "launched": [], "finished": [], "errors": []}
            self.synchronize()
            snapshot = self.store.snapshot()
            cancelled = {j["job_id"] for j in snapshot["jobs"] if j["cancel_requested"]}
            for row in snapshot["stages"]:
                if row["status"] not in {"running", "suspect"}:
                    continue
                try:
                    self._reconcile(row, row["job_id"] in cancelled, report)
                except Exception as error:
                    # Any uncertainty retains the lease; never turn RPC errors
                    # or broken output receipts into permission to reuse a GPU.
                    report["errors"].append({
                        "job_id": row["job_id"], "stage": row["stage"], "error": str(error),
                    })
            for _ in range(max_launches):
                try:
                    blocked = self.unavailable()  # failure is fail-closed
                    blocked_runs = self.blocked_runs()
                except Exception as error:
                    report["errors"].append({"error": f"resource probe failed: {error}"})
                    break
                claim = self.store.claim(blocked, blocked_runs)
                if not claim:
                    break
                launch_requested = False
                try:
                    command = self.command(claim)
                    identity = self.processes.prepare(
                        claim, command.argv, command.cwd, command.env,
                        compatibility_lock=command.compatibility_lock,
                    )
                    if not self.store.heartbeat(
                        claim["job_id"], claim["stage"], claim["token"], identity,
                    ):
                        raise RuntimeError("attempt lost its scheduling fence before launch")
                    launch_requested = True
                    self.processes.launch(identity)
                    report["launched"].append(claim)
                except Exception as error:
                    report["errors"].append({**claim, "error": str(error)})
                    if not launch_requested:
                        # prepare only writes intent; single leadership proves
                        # we have not asked systemd to start this attempt. Keep
                        # the actual cause instead of reporting a fake crash on
                        # the next reconciliation pass. finish is token-fenced.
                        try:
                            self.store.finish(
                                claim["job_id"], claim["stage"], claim["token"],
                                process_exited=True,
                                error=f"stage launch preparation failed: {error}",
                            )
                        except Exception as persistence_error:
                            report["errors"].append({
                                **claim,
                                "error": "cannot persist preparation failure: "
                                f"{persistence_error}",
                            })
                    # After launch() was entered, a lost systemd reply is NOT
                    # evidence of exit. Retain the identity/lease for reconcile.
                    # Synchronize failures before claiming anything else.
                    break
            return report

    def _reconcile(self, row: dict, cancelled: bool, report: dict):
        identity = json.loads(row["process_identity"]) if row["process_identity"] else None
        if not identity:
            # Single leadership and the contract "persist identity then launch"
            # prove no process could have been launched for this claim.
            self.store.finish(
                row["job_id"], row["stage"], row["token"], process_exited=True,
                error="scheduler stopped before persisting launch identity",
            )
            report["finished"].append({"job_id": row["job_id"], "stage": row["stage"]})
            return
        directory = self.processes._directory(identity)
        if not (directory / "launch.json").exists():
            if cancelled:
                self.store.finish(
                    row["job_id"], row["stage"], row["token"],
                    process_exited=True, error="cancelled before launch",
                )
                return
            self.processes.launch(identity)  # durable prepare, interrupted before launch
        state = self.processes.inspect(identity)
        if cancelled and not state.get("exited"):
            self.processes.cancel(identity)
            return  # wait for independently confirmed cgroup exit next tick
        if not state.get("exited"):
            self.store.heartbeat(row["job_id"], row["stage"], row["token"])
            return
        manifest = None
        error = None
        if state.get("success") and not cancelled:
            try:
                manifest = self.validate(row)
                if not isinstance(manifest, dict) or not manifest:
                    raise ValueError("empty stage output manifest")
            except Exception as problem:
                error = f"stage output validation failed: {problem}"
        else:
            error = f"stage terminated without success: {state}"
        self.store.finish(
            row["job_id"], row["stage"], row["token"], process_exited=True,
            output_manifest=manifest, error=error,
        )
        report["finished"].append({"job_id": row["job_id"], "stage": row["stage"]})
