"""Create isolated A100 stage4 API/worker units without touching production."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
from pathlib import Path

from gsplat_service.config import Settings
from gsplat_service.stage4_process import write_json
from gsplat_service.stage4_resources import process_fingerprint, query_gpus
from pydantic import SecretStr


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()
    repo, root = args.repo.resolve(), args.root.resolve()
    if not root.is_relative_to(Path("/data/3dgs")) or root == Path("/data/3dgs/3dgs_app"):
        raise SystemExit("validation must use a separate data-disk root")
    if root.exists():
        raise SystemExit("validation root exists; inspect it instead of restarting blindly")
    service_names = ["gsplat-stage4-validation-api", "gsplat-stage4-validation-worker"]
    for name in service_names:
        result = subprocess.run(["systemctl", "--user", "is-active", name], capture_output=True, check=False)
        if result.returncode == 0:
            raise SystemExit(f"unit already running: {name}")
    base = Settings(_env_file=[
        "/data/3dgs/3dgs_app/config/service.env", "/data/3dgs/3dgs_app/config/stage3-release.env",
    ])
    shared = {}
    for device in query_gpus():
        if device.index not in {"0", "5"}:
            continue
        for pid in device.pids:
            command = (Path(f"/proc/{pid}") / "cmdline").read_bytes().split(b"\0")
            # Exact pre-existing API/embedding residents only. New compute
            # workers, training processes and any GPU6/7 workload are excluded.
            if (len(command) >= 4 and command[1:3] == [b"-m", b"uvicorn"]
                    and command[3] in {b"app.main:app", b"app.embedding_worker:app"}):
                shared[str(pid)] = process_fingerprint(pid)
    settings = base.model_copy(update={
        "environment": "test", "data_root": root,
        "database_url": f"sqlite:///{root / 'service.db'}", "host": "127.0.0.1",
        "port": args.port, "public_base_url": f"http://127.0.0.1:{args.port}",
        "stage4_enabled": True, "scene_gpus": "0,1,2,3", "mobile_web_dir": None,
        "worldmirror_pipeline_script": repo / "scripts/run_scene_hybrid_experiment.sh",
        "stage4_shared_gpu_processes": json.dumps(shared),
        "image_dataset_import_root": Path(
            "/data/3dgs/3dgs_experiments/benchmark_expansion_20260926/datasets"
        ),
    })
    settings.ensure_directories()
    config = root / "config"
    config.mkdir(mode=0o700)
    environment = {}
    for name in type(settings).model_fields:
        value = getattr(settings, name)
        if value is not None:
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            environment[f"GSPLAT_{name.upper()}"] = str(value)
    environment["PYTHONPATH"] = str(repo / "services/backend/src")
    environment["PYTHONUNBUFFERED"] = "1"
    path = config / "service.env"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        for key, value in environment.items():
            stream.write(f"{key}={shlex.quote(value)}\n")
    write_json(config / "deployment.json", {
        "repo": str(repo), "root": str(root), "port": args.port,
        "gpu_allowlist": [0, 1, 2, 3, 4, 5], "shared_resident_pids": sorted(shared),
        "commit": subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip(),
    })
    python = "/data/3dgs/conda_envs/gsplat-service/bin/python"
    commands = [
        [python, "-m", "uvicorn", "gsplat_service.api:app", "--host", "127.0.0.1", "--port", str(args.port)],
        [python, "-m", "gsplat_service.stage4_service"],
    ]
    for name, command in zip(service_names, commands, strict=True):
        subprocess.run([
            "systemd-run", "--user", f"--unit={name}", "--service-type=exec",
            f"--property=EnvironmentFile={path}", f"--property=WorkingDirectory={repo}",
            "--property=Restart=on-failure", "--property=RestartSec=3", "--property=UMask=0077",
            *command,
        ], check=True)
    print(f"Isolated validation API at 127.0.0.1:{args.port}; production unchanged")


if __name__ == "__main__":
    main()
