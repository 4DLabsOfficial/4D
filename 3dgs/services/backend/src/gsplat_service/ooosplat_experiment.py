"""Isolated OOOSplat API/worker; no admissions to the production Stage5 graph.

Real API uploads, jobs, events and artifacts share the existing App database.
The durable private queue never invents WM exports or PyTorch checkpoints.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from .config import Settings
from .database import create_database_engine, create_session_factory
from .models import Job, utcnow
from .ooosplat_quality import FPS, ITERATIONS, preset_quality
from .pipeline import PipelineRunner
from .presets import PipelinePreset
from .repository import append_event
from .stage4_process import write_json

UPSTREAM_COMMIT = "c49963e61bf8636409db3af79422f724eec001c6"
ENV_FILES = [
    "/data/3dgs/3dgs_app/config/stage4-release.env",
    "/data/3dgs/3dgs_app/config/stage5-overrides.env",
    "/data1/3dgs/3dgs_app/config/data1-storage.env",
    "/data1/3dgs/3dgs_app/config/mobile-local-web.env",
]


def queue_directory(settings: Settings) -> Path:
    namespace = os.environ.get("OOOSPLAT_QUEUE_NAMESPACE", "ooosplat-full")
    if not re.fullmatch(r"ooosplat-[a-z0-9-]{1,48}", namespace):
        raise ValueError("invalid isolated queue namespace")
    return settings.data_root / namespace / "queue"


@dataclass(frozen=True)
class OOOSplatPreset(PipelinePreset):
    quality: str = "balanced"

    @property
    def algorithm(self) -> str:
        if os.environ.get("OOOSPLAT_MULTICAMERA_PROFILE") == "per-image-v1":
            return f"ooosplat-multicamera-undistorted-colmap421-ooobrush10-{self.quality}"
        return f"ooosplat-adaptive-matching-colmap-simple-radial-ooobrush10-{self.quality}"

    @classmethod
    def for_job(cls, preset: str) -> OOOSplatPreset:
        quality = preset_quality(preset)
        return cls(fps=FPS[quality], iterations=ITERATIONS[quality], quality=quality)

    @property
    def requires_checkpoint(self) -> bool:
        # Brush PLY is its genuine deliverable, not a gsplat .pt checkpoint.
        return False


def experiment_settings(repo: Path, gpu: int = 4, *, online: bool = False) -> Settings:
    if gpu not in range(8):
        raise ValueError("only physical GPUs 0–7 are authorized")
    portable = os.environ.get("GSPLAT_DEPLOY_CONFIG")
    if portable:
        path = Path(portable)
        if (not path.is_absolute() or path.resolve() != path or not path.is_file()
                or path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077):
            raise RuntimeError("Expected a private deployment file owned by the service user")
    settings = Settings(_env_file=portable or ENV_FILES)
    if settings.data_root.resolve() != Path("/data1/3dgs/3dgs_app"):
        raise RuntimeError("expected the existing App data1 storage root")
    settings.stage4_enabled = False
    settings.pin_pipeline_on_admission = False
    if not online:
        settings.external_integration_enabled = False
    settings.worldmirror_pipeline_script = repo / "scripts/run_ooosplat.sh"
    settings.worker_gpu_id = gpu
    settings.worker_gpu_pool = str(gpu)
    settings.scene_gpus = str(gpu)
    settings.splat_transform_bin = str(repo / "scripts/ooosplat_sog.py")
    settings.splat_transform_node_bin = None
    settings.splat_transform_gpu = "0"
    if portable:
        if settings.environment != "production":
            raise RuntimeError("Deployment requires production settings")
        settings.validate_runtime()
    if not online:
        settings.mobile_web_dir = None
    return settings


class ExperimentQueue:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root.parent / "queue.db"
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS stage_runs (job_id TEXT PRIMARY KEY, "
                "stage TEXT NOT NULL, status TEXT NOT NULL, attempt INTEGER NOT NULL, "
                "started REAL, finished REAL)"
            )
            db.commit()

    def enqueue(self, job_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("invalid API job ID")
        with (self.root.parent / "admission.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            deferred = self.root / "deferred"
            path = self.root / f"{job_id}.json"
            if not path.exists() and not (deferred / path.name).exists():
                if (self.root.parent / "draining.json").exists():
                    deferred.mkdir(exist_ok=True)
                    path = deferred / path.name
                write_json(
                    path,
                    {
                        "job_id": job_id,
                        "admitted_ns": time.time_ns(),
                        "pipeline": "ooosplat",
                        "upstream": UPSTREAM_COMMIT,
                    },
                )
        self.record(job_id, "waiting")
        return f"ooosplat-{job_id}"

    def record(self, job_id: str, status: str) -> None:
        with closing(sqlite3.connect(self.database)) as db:
            if status == "waiting":
                db.execute(
                    "INSERT OR IGNORE INTO stage_runs "
                    "VALUES (?, 'ooosplat', 'waiting', 1, NULL, NULL)",
                    (job_id,),
                )
            elif status == "running":
                db.execute(
                    "UPDATE stage_runs SET status='running', started=?, finished=NULL "
                    "WHERE job_id=?",
                    (time.time(), job_id),
                )
            else:
                db.execute(
                    "UPDATE stage_runs SET status=?, finished=? WHERE job_id=?",
                    (status, time.time(), job_id),
                )
            db.commit()

    def pending(self) -> list[dict]:
        return sorted(
            (
                json.loads(p.read_text())
                for p in [*self.root.glob("*.json"), *self.root.glob("deferred/*.json")]
            ),
            key=lambda row: (row["admitted_ns"], row["job_id"]),
        )

    def check_worker(self) -> None:
        # OS ownership, not Redis/Celery presence, proves this actual consumer
        # is alive. This remains valid during long native SfM/Brush subprocesses.
        with (self.root.parent / "worker.lock").open("r") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            raise RuntimeError("OOOSplat worker is not running")


def online_busy(settings: Settings) -> bool:
    for variant in ("stage4", "stage5"):
        path = settings.data_root / variant / "queue.db"
        if path.is_file():
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as queue:
                if queue.execute(
                    "SELECT COUNT(*) FROM stage_runs WHERE status IN ('waiting','running')"
                ).fetchone()[0]:
                    return True
    return False


def run_worker(settings: Settings) -> None:
    factory = create_session_factory(create_database_engine(settings))
    queue = ExperimentQueue(queue_directory(settings))
    # Prevent duplicate consumers, including across service restarts.
    with (queue.root.parent / "worker.lock").open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            candidate = None
            for entry in queue.pending():
                with factory() as session:
                    job = session.scalar(select(Job).where(Job.id == entry["job_id"]))
                    if job is None or job.status in {"completed", "failed", "cancelled"}:
                        continue
                    if job.status == "running":
                        # A restarted serial worker must not duplicate a partial
                        # run. Preserve its workspace and require a fresh retry.
                        job.status = "failed"
                        job.stage = "failed"
                        job.error_code = "experiment_worker_interrupted"
                        job.error_message = "OOOSplat worker interrupted; retry creates a fresh job"
                        job.completed_at = utcnow()
                        append_event(
                            session,
                            job,
                            stage="failed",
                            progress=job.progress,
                            message=job.error_message,
                            level="error",
                            kind="stage",
                        )
                        session.commit()
                        queue.record(job.id, "suspect")
                        continue
                    candidate = job.id
                    candidate_preset = OOOSplatPreset.for_job(job.preset)
                    break
            if candidate is None or online_busy(settings):
                time.sleep(2)
                continue
            with ExitStack() as locks:
                compatibility = locks.enter_context(settings.scene_gpu_lock_file.open("a"))
                card_path = (
                    settings.data_root / "stage5/gpu-locks" / f"gpu-{settings.worker_gpu_id}.lock"
                )
                card = locks.enter_context(card_path.open("a"))
                try:
                    fcntl.flock(compatibility, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(card, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    time.sleep(2)
                    continue
                # Online admissions have precedence at the lease boundary.
                if online_busy(settings):
                    continue
                free = subprocess.check_output(
                    [
                        "nvidia-smi",
                        f"--id={settings.worker_gpu_id}",
                        "--query-gpu=memory.free",
                        "--format=csv,noheader,nounits",
                    ],
                    text=True,
                )
                if int(free.strip()) < settings.stage4_min_free_gpu_mib:
                    time.sleep(2)
                    continue
                try:
                    queue.record(candidate, "running")
                    result = PipelineRunner(
                        settings, factory, preset_override=candidate_preset
                    ).run(candidate)
                    print(json.dumps(result), flush=True)
                    queue.record(candidate, result["status"])
                except Exception as error:
                    queue.record(candidate, "failed")
                    print(json.dumps({"job_id": candidate, "error": str(error)}), flush=True)


def main() -> None:
    import argparse

    from pydantic import SecretStr

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("api", "worker"))
    parser.add_argument("--gpu", type=int, choices=range(8), default=4)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--web-dir", type=Path, help="serve an independently built Web release")
    parser.add_argument("--port", type=int, default=8772)
    parser.add_argument("--listen-port", type=int, help="explicit staging port; online defaults remain 8765")
    parser.add_argument(
        "--online",
        action="store_true",
        help="preserve production Web/external protocol on port 8765",
    )
    args = parser.parse_args()
    if not 1024 <= args.port < 65536:
        parser.error("port must be between 1024 and 65535")
    if args.listen_port is not None and not 1024 <= args.listen_port < 65536:
        parser.error("listen-port must be between 1024 and 65535")
    settings = experiment_settings(args.repo.resolve(), args.gpu, online=args.online)
    if settings.recapture_enabled:
        from .recapture_resources import verify_vocabulary

        verify_vocabulary(args.repo.resolve(), settings.recapture_engines)
    if args.web_dir is not None:
        if not args.online or not (args.web_dir / "index.html").is_file():
            raise ValueError("--web-dir requires an existing online Web release")
        settings.mobile_web_dir = args.web_dir.resolve()
    if args.mode == "worker":
        os.environ["GPU"] = str(args.gpu)
        run_worker(settings)
        return
    # Initialize api.py's module-level default app with the same shared DB,
    # never an accidental relative development database in this worktree.
    for name in type(settings).model_fields:
        value = getattr(settings, name)
        if value is not None:
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            os.environ[f"GSPLAT_{name.upper()}"] = str(value)
    if not args.online:
        os.environ.pop("GSPLAT_MOBILE_WEB_DIR", None)
    import uvicorn

    from .api import create_app

    queue = ExperimentQueue(queue_directory(settings))
    uvicorn.run(
        create_app(settings, enqueue_job=queue.enqueue, queue_readiness_check=queue.check_worker),
        host="127.0.0.1",
        port=args.listen_port or (8765 if args.online else args.port),
        access_log=False,
    )


if __name__ == "__main__":
    main()
