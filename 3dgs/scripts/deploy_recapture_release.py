"""Operator-only, reversible rollout; never stops an active native job."""

from __future__ import annotations

import argparse
import fcntl
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
from gsplat_service.database import create_database_engine, create_session_factory
from gsplat_service.media import sha256_file
from gsplat_service.models import Job
from gsplat_service.ooosplat_experiment import (
    ExperimentQueue,
    experiment_settings,
    queue_directory,
)
from gsplat_service.recapture_resources import verify_vocabulary
from sqlalchemy import select

SERVICES = ("gsplat-api.service", "gsplat-ooosplat-worker.service")
DROPIN = "zzzzzzzzzzzzzzzzzz-recapture-20261104.conf"


def validated_driver(path):
    """Pin the installed native binary, not a fixed old toolchain filename."""
    driver = Path(path).resolve(strict=True)
    manifest = json.loads((driver.parent / "manifest.json").read_text())
    if (
        manifest.get("upstream") != "82d46203635dfb338f8fa5118c9c09bd66f905ec"
        or manifest.get("gpus") != list(range(6))
        or manifest.get("native_sha256") != sha256_file(driver)
    ):
        raise ValueError(
            "native runtime does not match its verified installation manifest"
        )
    return driver, manifest["native_sha256"]


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--web-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--release-id", default="20261104")
    parser.add_argument("--engine-dir", type=Path)
    parser.add_argument(
        "--driver",
        type=Path,
        default=Path("/data1/3dgs/toolchains/recapture-v2/splatcapture-recapture"),
    )
    args = parser.parse_args()
    repo = args.repo.resolve(strict=True)
    web = args.web_dir.resolve(strict=True)
    if not (web / "index.html").is_file():
        raise ValueError("Web release is missing")
    if run("git", "-C", str(repo), "branch", "--show-current") != "feature/recapture":
        raise ValueError("explicit feature/recapture checkout required")
    settings = experiment_settings(repo, 0, online=True)
    factory = create_session_factory(create_database_engine(settings))
    queue = ExperimentQueue(queue_directory(settings))
    if queue.root.parent.name != "ooosplat-full":
        raise ValueError("unexpected online queue")
    py = "/data/3dgs/conda_envs/gsplat-service/bin/python"
    prefix = f"/usr/bin/env PYTHONPATH={repo}/services/backend/src {py} -m "
    commands = {
        SERVICES[0]: prefix
        + f"gsplat_service.ooosplat_experiment api --repo {repo} --online --gpu 4 --web-dir {web}",
        SERVICES[1]: prefix
        + f"gsplat_service.ooosplat_pool pool --repo {repo} --gpus 0,1,2,3,4,5",
    }
    driver, driver_sha256 = validated_driver(args.driver)
    engines = driver.parent / "engines"
    if not driver.is_file() or not (engines / "linux/colmap/bin/colmap").is_file():
        raise ValueError("verified native runtime is missing")
    if args.engine_dir is not None:
        engines = args.engine_dir.resolve(strict=True)
        if not (engines / "linux/colmap/bin/colmap").is_file():
            raise ValueError("release engines missing")
    resource = verify_vocabulary(repo, engines)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.release_id):
        raise ValueError("invalid release ID")
    dropin = "zzzzzzzzzzzzzzzzzz-recapture-" + args.release_id + ".conf"
    targets = {s: Path("/etc/systemd/system") / (s + ".d") / dropin for s in SERVICES}
    if any(p.exists() for p in targets.values()):
        raise FileExistsError("release already configured; inspect, do not replace")
    backup = Path(
        tempfile.mkdtemp(
            prefix="recapture-release-", dir=settings.data_root / "maintenance"
        )
    )
    backup.chmod(0o700)
    for service in SERVICES:
        path = backup / (service + ".before.txt")
        path.write_text(run("systemctl", "cat", service))
        path.chmod(0o600)
    plan = {
        "repo": str(repo),
        "commit": run("git", "-C", str(repo), "rev-parse", "HEAD"),
        "web": str(web),
        "backup": str(backup),
        "services": list(SERVICES),
        "cache_retention": True,
        "gpus": list(range(6)),
        "vocabulary": resource,
        "driver": str(driver),
        "driver_sha256": driver_sha256,
    }
    (backup / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    if not args.apply:
        print(json.dumps(dict(plan, applied=False)))
        return
    client = httpx.Client(trust_env=False, timeout=10)
    applied = []
    try:
        # Same lock as the coordinator: no launch can race the idle check.
        with (queue.root.parent / "gpu-reservations.lock").open("a") as reservations:
            fcntl.flock(reservations, fcntl.LOCK_EX)
            ids = [row["job_id"] for row in queue.pending()]
            with factory() as session:
                active = session.scalars(
                    select(Job.id).where(Job.id.in_(ids), Job.status == "running")
                ).all()
            if active:
                raise RuntimeError("online native job is active; wait before release")
            # Stop only the idle coordinator. Independently supervised native
            # cgroups are never stopped by this deployment script.
            run("sudo", "-n", "systemctl", "stop", SERVICES[1])
        for service, target in targets.items():
            contents = (
                "[Service]\nWorkingDirectory="
                + str(repo)
                + "\nExecStart=\nExecStart="
                + commands[service]
                + "\n"
            )
            contents += 'Environment="GSPLAT_RECAPTURE_ENABLED=true"\n'
            contents += 'Environment="GSPLAT_RECAPTURE_DRIVER=' + str(driver) + '"\n'
            contents += 'Environment="GSPLAT_RECAPTURE_ENGINES=' + str(engines) + '"\n'
            if service == SERVICES[0]:
                contents += 'Environment="GSPLAT_MOBILE_CLOUD_WEB_ENABLED=true"\n'
            source = backup / (service + ".new.conf")
            source.write_text(contents)
            run("sudo", "-n", "install", "-m", "0644", str(source), str(target))
            applied.append(target)
        run("sudo", "-n", "systemctl", "daemon-reload")
        run("sudo", "-n", "systemctl", "start", SERVICES[1])
        run("sudo", "-n", "systemctl", "restart", SERVICES[0])
        token = settings.external_api_token.get_secret_value()
        for _ in range(60):
            try:
                ready = client.get("http://127.0.0.1:8765/api/v1/health/ready")
                cap = client.get(
                    "http://127.0.0.1:8765/v1/3dgs/datasets/300/recapture-source",
                    headers={"Authorization": "Bearer " + token},
                )
                if (
                    ready.status_code == 200
                    and cap.status_code == 200
                    and cap.json().get("available")
                ):
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("release readiness/cached-source verification failed")
        result = dict(
            plan,
            applied=True,
            ready_http=ready.status_code,
            source=cap.json(),
            pids={
                s: int(run("systemctl", "show", s, "-p", "MainPID", "--value"))
                for s in SERVICES
            },
        )
        (backup / "verified.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result))
    except BaseException:
        # Recoverable rollback: archive our own newly installed drop-ins only.
        # Never touch any pre-existing service file, task, data, or other app.
        for target in applied:
            run(
                "sudo",
                "-n",
                "mv",
                str(target),
                str(backup / (target.parent.name + ".rolled-back.conf")),
            )
        run("sudo", "-n", "systemctl", "daemon-reload")
        run("sudo", "-n", "systemctl", "start", SERVICES[1])
        if applied:
            run("sudo", "-n", "systemctl", "restart", SERVICES[0])
        raise
    finally:
        client.close()


if __name__ == "__main__":
    main()
