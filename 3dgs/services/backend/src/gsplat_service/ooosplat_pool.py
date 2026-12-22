"""FIFO whole-job scheduler: independent OOOSplat jobs on physical GPU0–7.

Reuse the existing durable systemd/cgroup supervisor, not threaded runners.
A native trainer and its descendants outlive a coordinator restart safely;
their card is reusable only after systemd confirms the cgroup has exited.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import select

from .database import create_database_engine, create_session_factory
from .models import Job, utcnow
from .ooosplat_experiment import (
    ExperimentQueue,
    OOOSplatPreset,
    experiment_settings,
    online_busy,
    queue_directory,
)
from .pipeline import PipelineRunner
from .repository import append_event
from .stage4_process import SystemdStages, write_json
from .stage4_resources import query_gpus, unavailable_gpus

TERMINAL = {"completed", "failed", "cancelled"}


def gpu_list(value: str) -> list[int]:
    devices = [int(item) for item in value.split(",")]
    if not devices or len(set(devices)) != len(devices) or any(g not in range(8) for g in devices):
        raise ValueError("distinct physical GPUs 0–7 only")
    return devices


def mark_interrupted(factory, queue, job_id: str, detail: str) -> None:
    with factory() as session:
        job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if job is None or job.status in TERMINAL:
            return
        job.status = job.stage = "failed"
        job.process_pid = None
        job.error_code = "ooosplat_worker_interrupted"
        job.error_message = detail
        job.completed_at = utcnow()
        append_event(
            session,
            job,
            stage="failed",
            progress=job.progress,
            message=detail,
            level="error",
            kind="stage",
        )
        session.commit()
    queue.record(job_id, "failed")


class WholeJobPool:
    def __init__(self, settings, factory, repo: Path, devices: list[int], *, stages=None):
        self.settings, self.factory, self.repo, self.devices = settings, factory, repo, devices
        self.queue = ExperimentQueue(queue_directory(settings))
        self.root = self.queue.root.parent / "claims"
        self.root.mkdir(exist_ok=True)
        self.stages = stages or SystemdStages(
            self.queue.root.parent / "attempts", settings.data_root / "stage5/gpu-locks"
        )

    def available(self, gpu: int) -> bool:
        path = self.settings.data_root / "stage5/gpu-locks" / f"gpu-{gpu}.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.settings.scene_gpu_lock_file.parent.mkdir(parents=True, exist_ok=True)
        with self.settings.scene_gpu_lock_file.open("a") as compat, path.open("a") as card:
            try:
                fcntl.flock(compat, fcntl.LOCK_SH | fcntl.LOCK_NB)
                fcntl.flock(card, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            # No resident-PID exceptions, process-name heuristics or utilization
            # thresholds. Probe failure raises before a claim can be created.
            return str(gpu) not in unavailable_gpus(
                query_gpus(), {str(gpu)}, min_free_mib=self.settings.stage4_min_free_gpu_mib
            )

    def tick(self) -> None:
        # Serialize whole-job reservations. Keep the same lock during the
        # transition while an already-running legacy matcher may hold loans.
        with (self.queue.root.parent / "gpu-reservations.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._tick_locked()

    def _archive_deferred(self, path: Path, claim: dict) -> None:
        deferred = self.root / "deferred"
        deferred.mkdir(exist_ok=True)
        destination = deferred / f"{claim['job_id']}.{claim['identity']['token']}.json"
        if destination.exists():
            raise RuntimeError("deferred GPU attempt already archived")
        path.rename(destination)

    def _tick_locked(self) -> None:
        busy, claimed = set(), set()
        # Recover from disk on every tick. A heartbeat timeout never frees a card.
        for path in sorted(self.root.glob("*.json")):
            claim = json.loads(path.read_text())
            claimed.add(claim["job_id"])
            if claim.get("settled"):
                if claim.get("admission_deferred"):
                    self._archive_deferred(path, claim)
                    claimed.discard(claim["job_id"])
                continue
            gpu = claim["gpu"]
            if gpu not in self.devices:
                raise RuntimeError("active claim outside authorized pool")
            state = self.stages.inspect(claim["identity"])
            if not state["exited"]:
                busy.add(gpu)
                continue
            with self.factory() as session:
                job = session.get(Job, claim["job_id"])
                status = job.status if job else "cancelled"
            receipt = state.get("receipt") or {}
            if (status == "queued" and receipt.get("admission_deferred") is True
                    and receipt.get("status") == "deferred" and receipt.get("returncode") == 75):
                # A foreign process can start after the coordinator's snapshot.
                # The child rechecked under its GPU lock and never ran PipelineRunner.
                # Archive that exact attempt and retry the SAME queue item in FIFO.
                claim.update(settled=True, admission_deferred=True, execution=state)
                write_json(path, claim)
                self._archive_deferred(path, claim)
                claimed.discard(claim["job_id"])
                continue
            if status not in TERMINAL:
                mark_interrupted(
                    self.factory,
                    self.queue,
                    claim["job_id"],
                    "OOOSplat execution ended without publishing; retry creates a fresh job",
                )
            # Do not extend actual processing by the coordinator's polling delay.
            claim.update(settled=True, execution=state)
            write_json(path, claim)

        if online_busy(self.settings) or (self.queue.root.parent / "draining.json").exists():
            return
        for row in self.queue.pending():
            job_id = row["job_id"]
            if job_id in claimed:
                continue
            with self.factory() as session:
                job = session.get(Job, job_id)
                if job is None or job.status in TERMINAL:
                    continue
                status = job.status
            if status == "running":
                mark_interrupted(
                    self.factory,
                    self.queue,
                    job_id,
                    "Previous serial worker interrupted; retry creates a fresh job",
                )
                continue
            gpu = next((g for g in self.devices if g not in busy and self.available(g)), None)
            if gpu is None:
                break  # FIFO: newer jobs cannot jump ahead of this ready job.
            token = uuid.uuid4().hex
            claim = {"job_id": job_id, "stage": "ooosplat", "gpus": [str(gpu)], "token": token}
            argv = [
                sys.executable,
                "-m",
                "gsplat_service.ooosplat_pool",
                "task",
                "--repo",
                str(self.repo),
                "--gpu",
                str(gpu),
                "--job-id",
                job_id,
            ]
            task_environment = {
                "PYTHONPATH": str(self.repo / "services/backend/src"),
                "GPU": str(gpu),
                "GSPLAT_STAGE4_MIN_FREE_GPU_MIB": str(self.settings.stage4_min_free_gpu_mib),
                "PYTHONUNBUFFERED": "1",
                "OMP_NUM_THREADS": "8",
                "OPENBLAS_NUM_THREADS": "1",
                "OOOSPLAT_QUEUE_NAMESPACE": self.queue.root.parent.name,
                "OOOSPLAT_MULTICAMERA_PROFILE": os.environ.get("OOOSPLAT_MULTICAMERA_PROFILE", ""),
            }
            # systemd tasks do not inherit the coordinator environment implicitly.
            for variable in (
                "GSPLAT_DEPLOY_CONFIG",
                "OOOSPLAT_VIDEO_GEOMETRY_PYTHON",
                "OOOSPLAT_MAIN_MAP_IMAGES",
                "OOOSPLAT_BALANCED_MAX_SPLATS",
                "OOOSPLAT_MAIN_MAP_MATCHING_PROFILE",
                "OOOSPLAT_DYNAMIC_FRAME_PROFILE",
                "OOOSPLAT_DYNAMIC_CLI_SHA256",
                "OOOSPLAT_CLI",
                "OOOSPLAT_LIGHTGLUE_PROFILE",
                "OOOSPLAT_LIGHTGLUE_RUNTIME",
                "OOOSPLAT_LIGHTGLUE_PYTHON",
                "OOOSPLAT_PLAIN_SFM_PROFILE",
                "OOOSPLAT_FEATURE_REUSE_PROFILE",
                "OOOSPLAT_CANDIDATE_PROFILE",
                "OOOSPLAT_LOCAL_BA_PROFILE",
                "OOOSPLAT_RETRIEVAL_RUNTIME",
                "OOOSPLAT_BRUSH_EXPORT_PROFILE",
                "OOOSPLAT_BRUSH_EXPORT_MANIFEST",
                "OOOSPLAT_BRUSH_EXPORT_MANIFEST_SHA256",
                "GSPLAT_RECAPTURE_ENABLED",
                "GSPLAT_RECAPTURE_DRIVER",
                "GSPLAT_RECAPTURE_ENGINES",
                "GSPLAT_SOURCE_REUSE_ENABLED",
                "GSPLAT_RUNTIME_RESOURCE_LIMITS_ENABLED",
                "GSPLAT_RUNTIME_DOWNLOAD_SLOTS",
                "GSPLAT_RUNTIME_SFM_SLOTS",
                "GSPLAT_RUNTIME_SFM_THREADS",
            ):
                if os.environ.get(variable):
                    task_environment[variable] = os.environ[variable]
            identity = self.stages.prepare(
                claim,
                argv,
                self.repo,
                task_environment,
                compatibility_lock=self.settings.scene_gpu_lock_file,
                gpu_admission_policy="foreign-compute-free-v1",
            )
            write_json(
                self.root / f"{job_id}.json",
                {
                    "job_id": job_id,
                    "gpu": gpu,
                    "identity": identity,
                    "settled": False,
                },
            )
            # Persist before launch. An uncertain launch retains its reservation.
            self.stages.launch(identity)
            busy.add(gpu)
            claimed.add(job_id)
            print(json.dumps({"job_id": job_id, "gpu": gpu, "unit": identity["unit"]}), flush=True)


def run_task(settings, factory, job_id: str) -> int:
    queue = ExperimentQueue(queue_directory(settings))
    with factory() as session:
        job = session.get(Job, job_id)
        if job is None or job.status in TERMINAL:
            queue.record(job_id, job.status if job else "cancelled")
            return 0
        if job.status != "queued":
            return 1
        preset = OOOSplatPreset.for_job(job.preset)
    queue.record(job_id, "running")
    try:
        result = PipelineRunner(
            settings,
            factory,
            preset_override=preset,
        ).run(job_id)
        queue.record(job_id, result["status"])
        print(json.dumps(result), flush=True)
        return 0
    except Exception as error:
        queue.record(job_id, "failed")
        print(json.dumps({"job_id": job_id, "error": str(error)}), flush=True)
        return 1


def defer_queued(settings, factory) -> None:
    """Drain the already-loaded serial worker without interrupting its live job."""
    queue = ExperimentQueue(queue_directory(settings))
    with (queue.root.parent / "admission.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        write_json(queue.root.parent / "draining.json", {"started": time.time()})
        deferred = queue.root / "deferred"
        deferred.mkdir(exist_ok=True)
        with factory() as session:
            for path in queue.root.glob("*.json"):
                job = session.get(Job, path.stem)
                if job and job.status == "queued":
                    path.rename(deferred / path.name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("pool", "task", "drain"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--gpus", type=gpu_list, default=gpu_list("0,1,2,3,4,5,6,7"))
    parser.add_argument("--gpu", type=int, choices=range(8), default=4)
    parser.add_argument("--job-id")
    args = parser.parse_args()
    repo = args.repo.resolve()
    settings = experiment_settings(repo, args.gpu, online=True)
    if settings.recapture_enabled and args.mode != "drain":
        from .recapture_resources import verify_vocabulary

        verify_vocabulary(repo, settings.recapture_engines)
    factory = create_session_factory(create_database_engine(settings))
    if args.mode == "task":
        if (
            not args.job_id
            or len(args.job_id) != 32
            or any(c not in "0123456789abcdef" for c in args.job_id)
        ):
            raise ValueError("invalid job ID")
        if not os.environ.get("STAGE4_ATTEMPT_TOKEN"):
            raise RuntimeError("task must be launched by the GPU lease/cgroup supervisor")
        os.environ["GPU"] = str(args.gpu)
        raise SystemExit(run_task(settings, factory, args.job_id))
    if args.mode == "drain":
        defer_queued(settings, factory)
        return
    pool = WholeJobPool(settings, factory, repo, args.gpus)
    with (pool.queue.root.parent / "worker.lock").open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (pool.queue.root.parent / "admission.lock").open("a") as admission:
            fcntl.flock(admission, fcntl.LOCK_EX)
            (pool.queue.root.parent / "draining.json").unlink(missing_ok=True)
        last_cache_maintenance = 0.0
        while True:
            try:
                pool.tick()
                if settings.recapture_enabled and time.monotonic() - last_cache_maintenance >= 60:
                    from .recapture_retention import maintain

                    maintain(settings, factory)
                    last_cache_maintenance = time.monotonic()
            except Exception as error:
                print(json.dumps({"pool_error": str(error)}), flush=True)
            time.sleep(2)


if __name__ == "__main__":
    main()
