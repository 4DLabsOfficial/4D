"""Verify real Ceres dense CUDA and cuDSS solvers, not full-scene quality.

Only two BA iterations on a read-only reference; isolated outputs, shared
scheduler locks, one owned GPU0–5. No App admission or reference mutation.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import re
import struct
import subprocess
import time
from pathlib import Path

from ooosplat_engine import (
    BA_PROFILE,
    BA_PROFILE_VARIABLE,
    BACKEND_VARIABLE,
    ba_configuration,
    colmap_ba_arguments,
    colmap_configuration,
    engine_environment,
    verify_colmap,
)


def fingerprint(root: Path) -> dict:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.glob("*.bin"))
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gpu", type=int, choices=range(6), required=True)
    parser.add_argument("--data-root", type=Path, default=Path("/data1/axzt/3dgs_app"))
    parser.add_argument(
        "--scene-lock", type=Path, default=Path("/data1/axzt/3dgs_app/locks/scene-accuracy.lock")
    )
    args = parser.parse_args()
    reference, root = args.reference.resolve(strict=True), args.output.resolve()
    if reference.is_relative_to(root) or root.is_relative_to(reference):
        raise ValueError("output must be isolated from the reference")
    before = fingerprint(reference)
    if not {"cameras.bin", "images.bin", "points3D.bin"} <= before.keys():
        raise ValueError("reference must be a complete binary reconstruction")
    with (reference / "images.bin").open("rb") as stream:
        images = struct.unpack("<Q", stream.read(8))[0]
    if not 51 <= images <= 200:
        raise ValueError("use a 51–200 registered-image model to exercise both CUDA solvers")
    root.mkdir(parents=True, exist_ok=False)
    card = args.data_root / "stage5/gpu-locks" / f"gpu-{args.gpu}.lock"
    env = engine_environment(args.gpu)
    env.update({BACKEND_VARIABLE: "native-success42", BA_PROFILE_VARIABLE: BA_PROFILE})
    config = verify_colmap(colmap_configuration(env))
    env["LD_LIBRARY_PATH"] = config["library_path"]
    env.pop("LD_PRELOAD", None)
    env["MKL_NUM_THREADS"] = "1"
    results = []
    with args.scene_lock.open("a") as compat, card.open("a") as lease:
        fcntl.flock(compat, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        free = subprocess.check_output(
            [
                "nvidia-smi",
                f"--id={args.gpu}",
                "--query-gpu=memory.free",
                "--format=csv,noheader,nounits",
            ],
            text=True,
        )
        if int(free.strip()) < 32768:
            raise RuntimeError("leased card has insufficient free memory")
        for solver, extra in (
            ("dense", []),
            ("sparse", ["--BundleAdjustmentCeres.max_num_images_direct_dense_gpu_solver", "50"]),
        ):
            output = root / solver
            output.mkdir()
            argv = colmap_ba_arguments(
                [
                    "bundle_adjuster",
                    "--input_path",
                    str(reference),
                    "--output_path",
                    str(output),
                    "--log_level",
                    "3",
                    "--BundleAdjustmentCeres.max_num_iterations",
                    "2",
                    *extra,
                ],
                env,
            )
            started = time.monotonic()
            log = root / f"{solver}.log"
            with log.open("x") as stream:
                process = subprocess.run(
                    [config["binary"], *argv],
                    env=env,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    timeout=180,
                    pass_fds=(compat.fileno(), lease.fileno()),
                )
            text = log.read_text(errors="replace")
            proof = [
                line.strip()
                for line in text.splitlines()
                if "algebra_library" in line.lower() or "algebra library" in line.lower()
            ]
            marker = "CUDA_SPARSE" if solver == "sparse" else "CUDA"
            fallback = bool(
                re.search(
                    r"GPU-based bundle adjustment failed|Falling back to CPU|"
                    r"CUDA initialization failed",
                    text,
                    re.IGNORECASE,
                )
            )
            success = (
                process.returncode == 0 and any(marker in line for line in proof) and not fallback
            )
            results.append(
                {
                    "solver": solver,
                    "returncode": process.returncode,
                    "gpu_verified": success,
                    "library_proof": proof,
                    "cpu_fallback_detected": fallback,
                    "elapsed_seconds": time.monotonic() - started,
                    "arguments": argv,
                    "log": str(log),
                }
            )
            print(json.dumps(results[-1]), flush=True)
    unchanged = fingerprint(reference) == before
    report = {
        "physical_gpu": args.gpu,
        "cuda_visible_devices": env["CUDA_VISIBLE_DEVICES"],
        "ba_profile": ba_configuration(env),
        "reference_unchanged": unchanged,
        "reference_registered_images": images,
        "results": results,
        "purpose": "two-iteration solver compatibility smoke, NOT quality or full-scene timing",
    }
    (root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    if not unchanged or not all(result["gpu_verified"] for result in results):
        raise RuntimeError("real CUDA solver verification failed; inspect isolated logs")


if __name__ == "__main__":
    main()
