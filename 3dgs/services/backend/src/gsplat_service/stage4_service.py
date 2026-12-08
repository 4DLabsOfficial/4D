"""Stage4 API queue driver. Separate DB/root/service; never replaces stage3 implicitly."""

from __future__ import annotations

import fcntl
import json
import shutil
import signal
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import or_, select

from .config import Settings, get_settings
from .database import standalone_session_factory
from .external_protocol import ExternalJobIO
from .models import ExternalJob, Job, Upload, utcnow
from .repository import append_event
from .stage4_admission import deliver_admissions
from .stage4_plan import command_for, create_plan, validate_outputs
from .stage4_policy import SIX_GPU_POOLS, STAGE5_GPU_POOLS
from .stage4_process import SystemdStages, write_json
from .stage4_resources import query_gpus, unavailable_gpus, verified_shared_pids
from .stage4_runtime import StageCoordinator
from .stage4_scheduler import SCENE_STAGES, STAGE5_STAGES, SchedulerStore


class Stage4Service:
    def __init__(self, settings: Settings, factory, *, processes=None, gpu_probe=query_gpus):
        if not settings.stage4_enabled:
            raise ValueError("stage4 is not enabled for this isolated API database")
        self.settings = settings
        self.factory = factory
        settings.ensure_directories()
        stage5 = settings.reconstruction_variant == "stage5"
        self.stages = STAGE5_STAGES if stage5 else SCENE_STAGES
        self.pools = STAGE5_GPU_POOLS if stage5 else SIX_GPU_POOLS
        self.root = settings.data_root.resolve() / settings.reconstruction_variant
        self.store = SchedulerStore(self.root / "queue.db", self.pools, max_cpu=2, max_io=1)
        self.processes = processes or SystemdStages(self.root / "attempts", self.root / "gpu-locks")
        self.gpu_probe = gpu_probe
        self.notifications = ThreadPoolExecutor(max_workers=2, thread_name_prefix="stage4-callback")
        self.pending_notifications = {}
        self.next_notification = {}
        self.coordinator = StageCoordinator(
            self.store, self.processes, self.command,
            lambda row: validate_outputs(settings, row), self.unavailable,
            self.synchronize, self.blocked_runs,
        )

    def command(self, claim):
        with self.factory() as session:
            job = session.scalar(select(Job).where(Job.id == claim["job_id"]).with_for_update())
            if job is None or job.cancel_requested or job.status not in {"queued", "running"}:
                raise ValueError("job no longer accepts work")
            upload = session.get(Upload, job.upload_id)
            if upload is None:
                raise ValueError("upload metadata missing")
            create_plan(self.settings, job, upload)
            if job.status == "queued":
                job.status = "running"
                job.started_at = utcnow()
                job.project_path = str((self.settings.jobs_dir / job.id).resolve())
            job.gpu_index = int(claim["gpus"][0]) if claim["gpus"] else None
            append_event(
                session, job, stage=job.stage, progress=job.progress,
                message=f"Stage {claim['stage']} acquired resources: {','.join(claim['gpus']) or 'CPU'}",
                kind="log",
            )
            session.commit()
        return command_for(self.settings, claim)

    def unavailable(self):
        managed = set(self.pools["render"])
        compatibility = self.settings.scene_gpu_lock_file
        compatibility.parent.mkdir(parents=True, exist_ok=True)
        with compatibility.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return managed  # production owns its legacy exclusive lease
        return unavailable_gpus(
            self.gpu_probe(), managed, min_free_mib=self.settings.stage4_min_free_gpu_mib,
            explicitly_shared_pids=verified_shared_pids(self.settings.stage4_shared_gpu_processes),
        )

    def blocked_runs(self):
        snapshot = self.store.snapshot()
        sequences = {j["job_id"]: j["sequence"] for j in snapshot["jobs"]}
        by_job = {}
        for row in snapshot["stages"]:
            by_job.setdefault(row["job_id"], {})[row["stage"]] = row["status"]
        ready_training = [
            sequences[job_id] for job_id, stages in by_job.items()
            if stages.get("mapping") == "completed" and stages.get("training") == "waiting"
        ]
        cutoff = (
            min(ready_training)
            if (self.settings.stage4_upstream_backlog > 0
                and len(ready_training) >= self.settings.stage4_upstream_backlog) else None
        )
        memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        available_mib = int(memory["MemAvailable"].split()[0]) // 1024
        disk_gib = shutil.disk_usage(self.settings.data_root).free / (1024**3)
        pressure = (
            available_mib < self.settings.stage4_min_free_ram_mib
            or disk_gib < self.settings.stage4_min_free_disk_gib
        )
        blocked = set()
        for row in snapshot["stages"]:
            if row["status"] != "waiting":
                continue
            # Small manifest/network publication is allowed to drain completed
            # jobs; publication needs a smaller but still real disk/RAM reserve.
            if pressure and (row["stage"] != "publish" or disk_gib < 10 or available_mib < 8192):
                blocked.add((row["job_id"], row["stage"]))
            if cutoff is not None and sequences[row["job_id"]] > cutoff:
                if row["stage"] in {"prepare", "worldmirror", "features"}:
                    blocked.add((row["job_id"], row["stage"]))
        return blocked

    def synchronize(self):
        deliver_admissions(self.factory, self.store, stages=self.stages)
        snapshot = self.store.snapshot()
        grouped = {}
        for row in snapshot["stages"]:
            grouped.setdefault(row["job_id"], []).append(row)
        with self.factory() as session:
            for job_id, rows in grouped.items():
                job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
                if job is None:
                    self.store.cancel(job_id)
                    continue
                running = any(row["status"] in {"running", "suspect"} for row in rows)
                failures = [row for row in rows if row["status"] == "failed"]
                if failures and not job.error_code and not job.cancel_requested:
                    first = min(failures, key=lambda row: row["ordinal"])
                    job.error_code = "stage4_phase_failed"
                    job.error_message = f"{first['stage']}: {first['error']}"[-4000:]
                if job.cancel_requested or failures or job.status in {"failed", "cancelled"}:
                    self.store.cancel(job_id)
                if job.status in {"completed", "failed", "cancelled"}:
                    continue
                terminal = None
                if not running:
                    if job.cancel_requested:
                        terminal = "cancelled"
                    elif failures or job.error_code:
                        terminal = "failed"
                    elif all(row["status"] == "completed" for row in rows):
                        terminal = "completed"
                if terminal:
                    job.status = terminal
                    job.process_pid = None
                    job.completed_at = utcnow()
                    append_event(
                        session, job, stage=terminal,
                        progress=100 if terminal == "completed" else job.progress,
                        message={"completed": "Reconstruction complete and published", "failed": job.error_message,
                                 "cancelled": "The reconstruction job was cancelled safely"}[terminal] or terminal,
                        kind="stage", level="info" if terminal == "completed" else "warning",
                    )
                    if terminal == "cancelled" and job.external_job:
                        job.external_job.status = "cancelled"
                        job.external_job.request_json = None
            session.commit()
        self._notifications()
        self._cleanup_published_external()

    def _cleanup_published_external(self):
        """Match the legacy cloud workflow: purge only acknowledged cloud jobs.

        Publication validation and process death have already been acknowledged
        before Job becomes completed. Local jobs and failed callbacks retain data.
        The receipt is outside the workspace, so a restart can finish cleanup.
        """
        with self.factory() as session:
            jobs = session.scalars(select(Job).join(ExternalJob).where(
                Job.status == "completed", ExternalJob.status == "completed",
                ExternalJob.callback_status == "success",
            )).all()
            for job in jobs:
                receipt = self.root / "cleanup" / f"{job.id}.json"
                if receipt.exists() or job.stage4_admission is None:
                    continue
                project = self.settings.jobs_dir / job.id
                if (project.is_symlink()
                        or project.resolve().parent != self.settings.jobs_dir.resolve()):
                    raise ValueError("unsafe cloud workspace cleanup target")
                receipt.parent.mkdir(parents=True, exist_ok=True)
                ExternalJobIO.purge_workspace(project)
                write_json(receipt, {"job_id": job.id, "platform_callback": "success"})

    def _notifications(self):
        # Retry state remains in ExternalJob; process restart cannot lose a
        # pending failure callback. Bound network work separately from GPUs.
        now = time.monotonic()
        for job_id, future in list(self.pending_notifications.items()):
            if future.done():
                self.next_notification[job_id] = now + 60
                self.pending_notifications.pop(job_id)
                try:
                    future.result()
                except Exception:
                    pass  # credentials retained in DB for the next attempt
        capacity = 2 - len(self.pending_notifications)
        if capacity <= 0:
            return
        with self.factory() as session:
            jobs = session.scalars(
                select(Job).join(ExternalJob).where(
                    Job.status == "failed", ExternalJob.request_json.is_not(None),
                    or_(ExternalJob.callback_status.is_(None),
                        ExternalJob.callback_status != "success"),
                )
            ).all()
            for job in jobs:
                if (job.id in self.pending_notifications
                        or self.next_notification.get(job.id, 0) > now):
                    continue
                self.pending_notifications[job.id] = self.notifications.submit(
                    ExternalJobIO(self.settings, self.factory).callback_failure,
                    job.id, RuntimeError(job.error_message or "reconstruction failed"),
                )
                capacity -= 1
                if capacity == 0:
                    break

    def tick(self):
        report = self.coordinator.tick()
        if report.get("leader"):
            write_json(self.root / "heartbeat.json", {"updated": time.time(), "report": report})
        return report

    def close(self):
        # Live GPU children belong to systemd and intentionally survive restart.
        self.notifications.shutdown(wait=False)


def main():
    settings = get_settings()
    service = Stage4Service(settings, standalone_session_factory())
    stopping = False
    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while not stopping:
            try:
                print(json.dumps(service.tick(), ensure_ascii=False), flush=True)
            except Exception as error:
                print(f"stage4 tick failed closed: {type(error).__name__}: {error}", flush=True)
            time.sleep(settings.stage4_poll_seconds)
    finally:
        service.close()


if __name__ == "__main__":
    main()
