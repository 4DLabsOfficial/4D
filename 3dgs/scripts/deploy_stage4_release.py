"""Explicit idle-only stage3 -> stage4 handover with validation and rollback files.

Run on A100 as developer after syncing a clean release worktree and web dist.
No algorithm, dataset or existing service configuration is deleted.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from gsplat_service.config import Settings
from gsplat_service.database import create_database_engine, create_session_factory
from gsplat_service.models import Job
from gsplat_service.stage4_policy import SIX_GPU_POOLS
from gsplat_service.stage4_process import write_json
from gsplat_service.stage4_resources import verified_shared_pids
from gsplat_service.stage4_scheduler import SchedulerStore
from pydantic import SecretStr
from sqlalchemy import select


def run(*command):
    return subprocess.run(command, check=True, text=True, capture_output=True).stdout.strip()


def active(settings):
    factory = create_session_factory(create_database_engine(settings))
    with factory() as session:
        return list(session.scalars(select(Job.id).where(Job.status.in_(["running", "queued"]))))


def write_private(path, text):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--validation-root", type=Path, required=True)
    parser.add_argument("--web", type=Path, required=True)
    args = parser.parse_args()
    repo, validation_root, web = args.repo.resolve(), args.validation_root.resolve(), args.web.resolve()
    if not repo.is_relative_to(Path("/data/3dgs/projects")) or not (web / "index.html").is_file():
        raise SystemExit("invalid release worktree/web build")
    if run("git", "-C", str(repo), "status", "--porcelain"):
        raise SystemExit("release worktree is dirty")
    if run("git", "-C", str(repo), "branch", "--show-current") != "stage4":
        raise SystemExit("release must be stage4")
    validation = Settings(_env_file=validation_root / "config/service.env")
    audit = json.loads((validation_root / "api-smoke.json").read_text())
    if {job["kind"] for job in audit["jobs"]} != {"phone-video", "train-photos"}:
        raise SystemExit("real video + photo API acceptance is missing")
    factory = create_session_factory(create_database_engine(validation))
    with factory() as session:
        for submitted in audit["jobs"]:
            job = session.get(Job, submitted["job_id"])
            if job is None or job.status != "completed":
                raise SystemExit(f"acceptance incomplete: {submitted['job_id']}")
            if not {a.kind for a in job.artifacts} >= {"source_ply", "mobile_sog", "preview_video"}:
                raise SystemExit("acceptance artifacts incomplete")
    if active(validation):
        raise SystemExit("validation jobs still active")
    snapshot = SchedulerStore(validation_root / "stage4/queue.db", SIX_GPU_POOLS).snapshot()
    if snapshot["leases"] or any(row["status"] in {"running", "suspect"} for row in snapshot["stages"]):
        raise SystemExit("validation processes/leases still active")
    if any(set(json.loads(row["gpus"])) - set("012345") for row in snapshot["stages"]):
        raise SystemExit("validation violated GPU allowlist")
    expected_shared = json.loads(validation.stage4_shared_gpu_processes)
    if set(map(int, expected_shared)) != set(verified_shared_pids(validation.stage4_shared_gpu_processes)):
        raise SystemExit("resident GPU processes changed; re-audit required")
    prod_root = Path("/data/3dgs/3dgs_app")
    prod = Settings(_env_file=[prod_root / "config" / name for name in (
        "service.env", "public-ingress.env", "stage3-release.env", "image-datasets-web.env",
    )])
    if active(prod):
        raise SystemExit("production queue is not empty")
    run("sudo", "-n", "true")
    backup = prod_root / "config/backups" / datetime.now(timezone.utc).strftime("before-stage4-%Y%m%d_%H%M%SZ")
    backup.mkdir(mode=0o700)
    for name in ("gsplat-api", "gsplat-worker@0"):
        write_private(backup / f"{name}.unit.txt", run("systemctl", "cat", name))
    # Back up this service's active inputs only, not unrelated NeuxScan/root
    # configuration archives which deliberately have different ownership.
    (backup / "config").mkdir(mode=0o700)
    for name in ("service.env", "public-ingress.env", "stage3-release.env", "image-datasets-web.env"):
        source = prod_root / "config" / name
        if source.is_file():
            shutil.copy2(source, backup / "config" / name)
    release = prod.model_copy(update={
        "stage4_enabled": True, "scene_gpus": "0,1,2,3", "splat_transform_gpu": "0",
        "worldmirror_pipeline_script": repo / "scripts/run_scene_hybrid_experiment.sh",
        "mobile_web_dir": web, "stage4_shared_gpu_processes": validation.stage4_shared_gpu_processes,
        "image_dataset_import_root": Path("/data/3dgs/3dgs_experiments/benchmark_expansion_20260926/datasets"),
    })
    release.validate_runtime()
    environment = {}
    for name in type(release).model_fields:
        value = getattr(release, name)
        if value is not None:
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            environment[f"GSPLAT_{name.upper()}"] = str(value)
    environment.update(PYTHONPATH=str(repo / "services/backend/src"), PYTHONUNBUFFERED="1")
    env_path = prod_root / "config/stage4-release.env"
    write_private(env_path, "".join(f"{key}={shlex.quote(value)}\n" for key, value in environment.items()))
    dropin = backup / "zzz-stage4-release.conf"
    dropin.write_text(f"[Service]\nWorkingDirectory={repo}\nEnvironmentFile=\nEnvironmentFile={env_path}\n")
    uid = os.getuid()
    unit = backup / "gsplat-stage4-worker.service"
    unit.write_text(f"""[Unit]
Description=Stage4 six-GPU ordered stage scheduler
After=network-online.target user@{uid}.service
Wants=network-online.target user@{uid}.service
[Service]
User=developer
Group=developer
WorkingDirectory={repo}
EnvironmentFile={env_path}
Environment=XDG_RUNTIME_DIR=/run/user/{uid}
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus
ExecStart=/data/3dgs/conda_envs/gsplat-service/bin/python -m gsplat_service.stage4_service
Restart=on-failure
RestartSec=3
UMask=0077
[Install]
WantedBy=multi-user.target
""")
    write_json(backup / "handover.json", {
        "repo": str(repo), "commit": run("git", "-C", str(repo), "rev-parse", "HEAD"),
        "validation_jobs": audit["jobs"], "gpu_allowlist": list(range(6)),
        "old_worker_enabled": run("systemctl", "is-enabled", "gsplat-worker@0"),
        "phase": "prepared",
    })
    # Fence new API admissions, then recheck to cover the initial read/stop race.
    run("sudo", "-n", "systemctl", "stop", "gsplat-api")
    if active(prod):
        run("sudo", "-n", "systemctl", "start", "gsplat-api")
        raise SystemExit("new production work arrived; original API restored, no worker changed")
    try:
        run("sudo", "-n", "systemctl", "stop", "gsplat-worker@0")
        for name in ("gsplat-stage4-validation-api", "gsplat-stage4-validation-worker", "gsplat-stage4-validation-tusd"):
            run("systemctl", "--user", "stop", name)
        run("sudo", "-n", "install", "-m", "644", str(unit), "/etc/systemd/system/gsplat-stage4-worker.service")
        run("sudo", "-n", "install", "-m", "644", str(dropin), "/etc/systemd/system/gsplat-api.service.d/zzz-stage4-release.conf")
        run("sudo", "-n", "systemctl", "daemon-reload")
        run("sudo", "-n", "systemctl", "enable", "--now", "gsplat-stage4-worker")
        run("sudo", "-n", "systemctl", "start", "gsplat-api")
        with httpx.Client(trust_env=False, timeout=5) as client:
            for _ in range(20):
                try:
                    response = client.get("http://127.0.0.1:8765/api/v1/health/ready")
                    if response.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("new API/worker readiness failed; inspect before rollback")
        run("sudo", "-n", "systemctl", "disable", "gsplat-worker@0")
        write_json(backup / "completed.json", {"ready": True, "commit": run("git", "-C", str(repo), "rev-parse", "HEAD")})
        print(f"Stage4 online, GPUs 0-5 only; rollback evidence: {backup}")
    except Exception:
        # Do not kill accepted stage4 jobs or blindly roll them into Celery.
        print(f"Handover incomplete. Inspect services/jobs first; backup: {backup}")
        raise


if __name__ == "__main__":
    main()
