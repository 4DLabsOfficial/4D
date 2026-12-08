"""Create a new isolated cloud-test runtime. Never edits an existing service/root."""

import argparse
import json
import os
import secrets
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in (
        "root",
        "source-root",
        "source-project",
        "driver",
        "engine-dir",
        "selector",
        "main-scripts",
        "selector-python",
        "service-python",
        "backend-src",
    ):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--source-name", required=True)
    parser.add_argument("--owner-customer", type=int, required=True)
    parser.add_argument("--owner-username", required=True)
    parser.add_argument("--port", type=int, default=18771)
    args = parser.parse_args()
    if (
        args.owner_customer < 1
        or args.port in (8765, 8080, 7080)
        or not 1024 <= args.port <= 65535
    ):
        parser.error("Explicit tenant and an independent test port required")
    for name, value in vars(args).items():
        if isinstance(value, Path) and (not value.is_absolute() or "\n" in str(value)):
            parser.error(f"Explicit absolute {name} required")
    if not args.source_project.resolve().is_relative_to(args.source_root.resolve()):
        parser.error("Initial project must be inside the explicit source root")
    if not (args.source_project / "project.json").is_file():
        parser.error("Complete native source required")
    os.umask(0o077)
    args.root.mkdir(parents=True, exist_ok=False, mode=0o700)

    def save(name, value):
        (args.root / name).write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        )

    (args.root / "token").write_text(secrets.token_urlsafe(48) + "\n")
    save(
        "sources.json",
        {args.source_id: {"path": str(args.source_project), "name": args.source_name}},
    )
    save(
        "acl.json",
        {
            args.source_id: {
                "customer_id": args.owner_customer,
                "username": args.owner_username,
            }
        },
    )
    save("engine-environment.json", {"OOOSPLAT_COLMAP_BACKEND": "ooosplat-060"})
    environment = {
        "PYTHONPATH": str(args.backend_src),
        "GSPLAT_RECAPTURE_ROOT": str(args.root),
        "GSPLAT_RECAPTURE_SOURCE_ROOT": str(args.source_root),
        "GSPLAT_RECAPTURE_SOURCES_MANIFEST": str(args.root / "sources.json"),
        "GSPLAT_RECAPTURE_DRIVER": str(args.driver),
        "GSPLAT_RECAPTURE_ENGINE_DIR": str(args.engine_dir),
        "GSPLAT_RECAPTURE_TOKEN_FILE": str(args.root / "token"),
        "GSPLAT_RECAPTURE_ENGINE_ENV_FILE": str(args.root / "engine-environment.json"),
        "GSPLAT_RECAPTURE_GPUS": "0,1,2,3,4,5",
        "GSPLAT_RECAPTURE_WORKERS": "1",
        "GSPLAT_RECAPTURE_CLOUD_ACL": str(args.root / "acl.json"),
        "GSPLAT_RECAPTURE_SELECTOR": str(args.selector),
        "GSPLAT_RECAPTURE_MAIN_SCRIPTS": str(args.main_scripts),
        "GSPLAT_RECAPTURE_SELECTOR_PYTHON": str(args.selector_python),
        "GSPLAT_RECAPTURE_CLOUD_PORT": str(args.port),
    }
    command = [
        "systemd-run",
        "--user",
        "--unit=splat-recapture-cloud-test-20261104",
        "--collect",
        "--working-directory=" + str(args.root),
        "--property=KillMode=mixed",
        "--property=TimeoutStopSec=75",
        "--property=UMask=0077",
        "--property=StandardOutput=append:" + str(args.root / "service.log"),
        "--property=StandardError=append:" + str(args.root / "service.log"),
    ]
    command += ["--setenv=" + key + "=" + value for key, value in environment.items()]
    command += [str(args.service_python), "-m", "gsplat_service.recapture_cloud"]
    save(
        "launch.json",
        {"command": command, "token_in_command": False, "production_modified": False},
    )
    subprocess.run(command, check=True)
    print(
        json.dumps(
            {"experimental_root": str(args.root), "port": args.port, "started": True}
        )
    )


if __name__ == "__main__":
    main()
