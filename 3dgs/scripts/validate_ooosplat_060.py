#!/usr/bin/env python3
"""A100 isolated smoke/E2E validation; takes a shared production GPU lease."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
import subprocess
from pathlib import Path

from ooosplat_060_runtime import BACKEND, ROOT, configuration


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gpu", type=int, required=True, choices=range(6))
    options = parser.parse_args()
    source = options.source.resolve(strict=True)
    output = options.output.resolve()
    if not output.is_relative_to(Path("/data1/3dgs/3dgs_experiments")) or output.exists():
        raise ValueError("validation output must be a NEW experiment directory on data1")
    lease = Path(f"/data1/3dgs/3dgs_app/stage5/gpu-locks/gpu-{options.gpu}.lock")
    with lease.open("a") as owned:
        fcntl.flock(owned, fcntl.LOCK_EX | fcntl.LOCK_NB)
        output.mkdir(parents=True)
        environment = os.environ.copy()
        environment.update(GPU=str(options.gpu), CUDA_VISIBLE_DEVICES=str(options.gpu),
                           CUDA_DEVICE_ORDER="PCI_BUS_ID", OOOSPLAT_COLMAP_BACKEND=BACKEND,
                           OOOSPLAT_QUALITY="balanced", XDG_CONFIG_HOME=str(output / "config"))
        for key in ("LD_PRELOAD", "LD_LIBRARY_PATH", "OOOSPLAT_BRUSH", "http_proxy", "https_proxy",
                    "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            environment.pop(key, None)
        runtime = configuration(environment)
        probe = output / "caspar-probe.db"
        with sqlite3.connect(probe) as database:
            # Totals-only fixture exercises capability probing, NOT fake
            # features fed to reconstruction. Real task uses its own new DB.
            for table in ("keypoints", "two_view_geometries"):
                database.execute(f"CREATE TABLE {table} (rows INTEGER)")
                database.execute(f"INSERT INTO {table} VALUES (2000000)")
        selection = subprocess.check_output(
            [str(ROOT / "ooosplat-ba-select"), "--colmap", runtime["binary"],
             "--database", str(probe)], text=True, env=environment,
        )
        (output / "native-smoke.json").write_text(json.dumps({
            "runtime": runtime, "physical_gpu": options.gpu,
            "caspar_probe": json.loads(selection),
            "probe_is_synthetic_capability_check_not_quality_benchmark": True,
        }, indent=2) + "\n")
        repository = Path(__file__).resolve().parents[1]
        job = output / "job"
        job.mkdir()
        with (output / "pipeline.log").open("x") as log:
            subprocess.run(["/usr/bin/python3", str(repository / "scripts/ooosplat_pipeline.py"),
                            str(source), str(job)], env=environment, stdout=log,
                           stderr=subprocess.STDOUT, check=True)
        with (output / "sog.log").open("x") as log:
            subprocess.run(["/usr/bin/python3", str(repository / "scripts/ooosplat_sog.py"),
                            "--gpu", "0", str(job / "results/model.ply"),
                            str(job / "results/model.sog")], env=environment, stdout=log,
                           stderr=subprocess.STDOUT, check=True)
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(job / "results/trajectory_color.mp4"),
                        "-f", "null", "-"], check=True)
        import zipfile
        with zipfile.ZipFile(job / "results/model.sog") as archive:
            if archive.testzip() is not None:
                raise RuntimeError("corrupt SOG artifact")
        (output / "validation-complete.json").write_text(json.dumps({
            "source": str(source), "summary": json.loads((job / "summary.json").read_text()),
            "artifacts": {name: (job / "results" / name).stat().st_size for name in (
                "model.ply", "model.sog", "trajectory_color.mp4")},
            "mp4_full_decode": "passed", "sog_crc": "passed",
        }, indent=2) + "\n")


if __name__ == "__main__":
    main()
