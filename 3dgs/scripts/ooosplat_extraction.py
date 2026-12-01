"""Validate real SIFT writes and recover transient CUDA failures in a fresh process.

COLMAP/SiftGPU can exit 0 after failing every image. A progress counter is not
proof of extraction. Preserve each failed attempt and never mix its potentially
invalid CUDA results into a retry. The same flags/images/GPU are retained.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path

from gpu_runtime import gpu_sfm_slot
from ooosplat_matching import option_value


def backup(source, target):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(target)) as destination:
            original.backup(destination)


def inventory(database):
    with closing(sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        images = db.execute("SELECT COUNT(*) FROM images").fetchone()[0]
        features = db.execute(
            "SELECT COUNT(*) FROM images i JOIN keypoints k ON k.image_id=i.image_id "
            "JOIN descriptors d ON d.image_id=i.image_id "
            "WHERE k.rows>0 AND d.rows=k.rows"
        ).fetchone()[0]
        return {"images": images, "complete_feature_images": features}


def cuda_failure(line):
    value = line.lower()
    return any(term in value for term in (
        "out of memory", "an illegal memory access", "cuda_error", "cuda error",
        "cuda driver version is insufficient", "no cuda-capable device",
    ))


def extract(command, environment, *, max_attempts=3):
    raw_database = Path(option_value(command[1:], "--database_path"))
    if raw_database.is_symlink():
        raise ValueError("extraction database must not be a symbolic link")
    database = raw_database.resolve()
    images = Path(option_value(command[1:], "--image_path")).resolve(strict=True)
    if not images.is_dir():
        raise ValueError("extraction requires a private database and prepared image directory")
    root = database.parent / ("splatcapture-extraction-" + uuid.uuid4().hex)
    root.mkdir(mode=0o700)
    baseline = root / "before.db"
    had_database = database.exists()
    if had_database:
        backup(database, baseline)
    report = {"profile": "validated-cuda-extraction-v1", "arguments": command,
              "physical_gpu": environment["GPU"], "quality_parameters_unchanged": True,
              "attempts": []}

    def save():
        pending = root / "receipt.pending"
        pending.write_text(json.dumps(report, indent=2) + "\n")
        pending.replace(root / "receipt.json")

    for attempt in range(1, max_attempts + 1):
        # Decode/selection may take minutes since the whole-job admission check.
        # Never acquire a CPU/IO slot while simply waiting for someone else's GPU.
        gpu_error = False
        started = time.monotonic()
        with gpu_sfm_slot(environment):
            with (root / f"attempt-{attempt}.log").open("x") as log:
                process = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, text=True, errors="replace")
                try:
                    for line in process.stdout:
                        log.write(line)
                        print(line, end="", file=sys.stderr, flush=True)
                        if cuda_failure(line) and not gpu_error:
                            gpu_error = True
                            # Only our exact child, never a foreign PID. Stop
                            # promptly instead of reporting 1200 failed images.
                            process.terminate()
                            try:
                                process.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait(timeout=15)
                    code = process.wait(timeout=15)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=15)
                    process.stdout.close()
        try:
            counts = inventory(database)
        except (OSError, sqlite3.Error):
            counts = {"images": 0, "complete_feature_images": 0}
        valid = code == 0 and not gpu_error and counts["complete_feature_images"] >= 2
        report["attempts"].append({"attempt": attempt, "returncode": code,
            "cuda_failure": gpu_error, "seconds": time.monotonic() - started,
            **counts, "valid": valid})
        save()
        if valid:
            print(f"[SplatCapture extraction] validated {counts['complete_feature_images']} "
                  "images with actual SIFT keypoints and descriptors", flush=True)
            return counts
        if not gpu_error or attempt == max_attempts:
            raise RuntimeError("COLMAP feature extraction failed validation: "
                               f"{counts['complete_feature_images']} valid images; "
                               f"CUDA failure={gpu_error}; exit={code}; evidence={root}")
        # The child is dead and this attempt exclusively owns its private DB.
        # Archive all failed bytes, including WAL, before restoring the baseline.
        archive = root / f"failed-{attempt}"
        archive.mkdir()
        for suffix in ("", "-wal", "-shm"):
            path = Path(str(database) + suffix)
            if path.exists():
                path.rename(archive / path.name)
        if had_database:
            backup(baseline, database)
        print("[SplatCapture extraction] CUDA attempt rejected; preserving diagnostics "
              "and retrying identical extraction after exclusive-GPU admission", flush=True)
        time.sleep(1)  # Context teardown; bounded by max_attempts for genuine faults.
