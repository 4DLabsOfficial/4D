"""Read-only batch evidence collector; never submits/retries/stops GPU jobs.

Run stage4_api_batch.py without --submit first to refresh its API status file.
This collector reads that snapshot, SQLite in mode=ro, and allowlisted summaries.
It deliberately excludes plans, environments, signed URLs and authentication.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def epoch(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None


def collect(status_path: Path, queue_path: Path, jobs_root: Path):
    snapshot = json.loads(status_path.read_text())
    now = time.time()
    with sqlite3.connect(queue_path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")  # One consistent scheduler snapshot, no service writes.
        stages = [dict(row) for row in db.execute(
            "SELECT s.job_id,s.stage,s.dependencies,s.status,s.attempt,s.gpus,"
            "s.started,s.finished,j.created FROM stage_runs s "
            "JOIN queue_jobs j ON j.job_id=s.job_id ORDER BY j.sequence,s.ordinal"
        )]
    by_job = {}
    for stage in stages:
        by_job.setdefault(stage["job_id"], []).append(stage)
    results = []
    for job in snapshot["jobs"]:
        job_id = job["id"]
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("invalid job ID in API snapshot")
        root = (jobs_root / job_id).resolve()
        if root.parent != jobs_root.resolve():
            raise ValueError("job workspace escapes data root")
        summary_path = root / "summary.json"
        summary = json.loads(summary_path.read_text()) if summary_path.is_file() else {}
        selected = {key: summary.get(key) for key in (
            "algorithm", "input_kind", "candidate_images", "registered_images",
            "training_view_images", "worldmirror_frames", "worldmirror_initialization_used",
            "training_initialization", "gaussians", "gpu_count", "batch_size_per_gpu",
            "global_batch_size", "effective_training_steps", "real_view_observations",
            "registration_timings",
        )}
        validation = summary.get("validation") or {}
        selected["metrics"] = {key: validation.get(key) for key in ("psnr", "ssim", "lpips")}
        created = epoch(job.get("created_at"))
        completed = epoch(job.get("completed_at"))
        runs = by_job.get(job_id, [])
        finished = {run["stage"]: run["finished"] for run in runs}
        timings = []
        for run in runs:
            dependencies = json.loads(run["dependencies"])
            dependency_times = [finished.get(dep) for dep in dependencies]
            ready = max(dependency_times) if dependency_times and all(
                value is not None for value in dependency_times
            ) else (run["created"] if not dependencies else None)
            started = run["started"]
            timings.append({
                "stage": run["stage"], "status": run["status"], "attempt": run["attempt"],
                "gpus": json.loads(run["gpus"]) if run["gpus"] else [],
                "execution_seconds": round(run["finished"] - started, 3)
                if started is not None and run["finished"] is not None else None,
                "running_seconds": round(now - started, 3)
                if started is not None and run["status"] in ("running", "suspect") else None,
                "ready_wait_seconds": round(max(0, started - ready), 3)
                if started is not None and ready is not None else None,
            })
        results.append({
            "job_id": job_id, "source": job["source"], "input_kind": job.get("input_kind"),
            "status": job["status"], "api_stage": job["stage"], "progress": job["progress"],
            "error_code": job.get("error_code"),
            "api_wall_seconds": round(completed - created, 3)
            if created is not None and completed is not None else None,
            "age_seconds": round(now - created, 3) if created is not None else None,
            "summary": selected, "stages": timings,
            "artifacts": [{key: item.get(key) for key in (
                "id", "kind", "filename", "size_bytes", "sha256",
            )} for item in job.get("artifacts", [])],
        })
    return {
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "api_snapshot_at": snapshot["updated"],
        "limitations": [
            "API/scheduler/files are independent snapshots, not a joint transaction.",
            "PSNR/SSIM refer to pipeline reference views, not independent geometric ground truth.",
            "Missing LPIPS means not computed; stages may overlap, do not sum as wall time.",
            "Per-stage timing covers the latest attempt only; API wall time includes queue/export.",
            "API running includes CPU preparation and waiting between stages, not only active GPUs.",
        ],
        "counts": {state: sum(row["status"] == state for row in results)
                   for state in ("queued", "running", "completed", "failed", "cancelled")},
        "jobs": results,
    }


def write_report(report, output: Path):
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    columns = ["source", "job_id", "status", "api_stage", "progress", "wall_minutes",
               "registered_images", "candidate_images", "worldmirror_frames", "gaussians",
               "psnr", "ssim", "lpips", "ply_mib", "sog_mib", "mp4_mib"]
    with (output / "report.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for job in report["jobs"]:
            row = {key: job.get(key) for key in columns[:5]}
            row["wall_minutes"] = round(job["api_wall_seconds"] / 60, 2) if job["api_wall_seconds"] is not None else None
            row.update({key: job["summary"].get(key) for key in columns[6:10]})
            row.update(job["summary"]["metrics"])
            for suffix in ("ply", "sog", "mp4"):
                sizes = [a["size_bytes"] for a in job["artifacts"]
                         if (a.get("filename") or "").lower().endswith("." + suffix)]
                row[suffix + "_mib"] = round(sum(sizes) / 2**20, 2) if sizes else None
            writer.writerow(row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--jobs-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--watch", action="store_true", help="Refresh existing API batch until terminal")
    parser.add_argument("--audit", type=Path)
    parser.add_argument("--corpus", type=Path)
    parser.add_argument("--interval", type=int, default=120)
    args = parser.parse_args()
    if args.watch:
        if (not args.audit or not args.audit.is_file() or not args.corpus
                or not args.corpus.is_file() or args.interval < 60):
            parser.error("watch requires existing audit/corpus and interval >= 60 seconds")
        ledger = json.loads(args.audit.read_text())
        if not ledger.get("submissions") or any(not r.get("job_id") for r in ledger["submissions"]):
            parser.error("watch requires a fully admitted existing batch, never submits jobs")
        expected_status = args.audit.with_name(args.audit.stem + "-status.json")
        if args.status.resolve() != expected_status.resolve():
            parser.error("status must match the audit's API snapshot")
    while True:
        try:
            if args.watch:
                # --submit is deliberately absent. No retry of algorithms or unknown POSTs.
                subprocess.run([
                    sys.executable, str(Path(__file__).with_name("stage4_api_batch.py")),
                    "--corpus", str(args.corpus), "--audit", str(args.audit),
                ], check=True, timeout=300, capture_output=True)
            report = collect(args.status, args.queue, args.jobs_root)
            if args.watch and {r["job_id"] for r in report["jobs"]} != {
                r["job_id"] for r in ledger["submissions"]
            }:
                raise ValueError("API snapshot does not cover the complete admitted batch")
            write_report(report, args.output)
            print(json.dumps({"at": report["collected_at"], **report["counts"]}), flush=True)
            if not args.watch or all(
                r["status"] in ("completed", "failed", "cancelled") for r in report["jobs"]
            ):
                return
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
            if not args.watch:
                raise
            # Avoid dumping private environments, signed URLs or HTTP authentication.
            print(json.dumps({"refresh_error": type(error).__name__}), flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
