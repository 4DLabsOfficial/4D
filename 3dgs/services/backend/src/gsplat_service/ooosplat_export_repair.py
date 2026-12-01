"""Repair only the known SOG-directory failure, retaining the trained model."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from sqlalchemy import select

from .database import create_database_engine, create_session_factory
from .models import Job, utcnow
from .ooosplat_experiment import ExperimentQueue, OOOSplatPreset, experiment_settings
from .pipeline import JobCancelled, PipelineRunner
from .repository import append_event


def repair(settings, factory, job_id):
    if not os.environ.get("STAGE4_ATTEMPT_TOKEN"):
        raise RuntimeError("export repair requires the isolated GPU supervisor")
    job_dir = settings.data_root / "jobs" / job_id
    for relative in ("results/model.ply", "results/trajectory_color.mp4", "summary.json"):
        path = job_dir / relative
        if (
            not path.is_file()
            or path.stat().st_size == 0
            or not path.resolve().is_relative_to(job_dir.resolve())
        ):
            raise ValueError("repair requires existing, nonempty, owned model/video/summary")
    queue = ExperimentQueue(settings.data_root / "ooosplat-full/queue")
    with factory() as session:
        job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if (
            job is None
            or job.status != "failed"
            or job.cancel_requested
            or "SOG input/output must share" not in (job.error_message or "")
        ):
            raise ValueError("not the known SOG directory failure; no job state changed")
        preset_name = job.preset
        with closing(sqlite3.connect(queue.database)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS processing_segments ("
                "job_id TEXT PRIMARY KEY, stage TEXT, status TEXT, attempt INTEGER, "
                "started REAL, finished REAL)"
            )
            db.execute(
                "INSERT INTO processing_segments VALUES (?, 'export_repair', 'running', "
                "1, ?, NULL)",
                (job_id, time.time()),
            )
            db.commit()
        job.status = "running"
        job.stage = "exporting"
        job.completed_at = None
        # The training happened on its original GPU. Do not rewrite training
        # provenance merely because export repair uses a different idle card.
        if job.gpu_index is not None:
            settings.scene_gpus = str(job.gpu_index)
        job.error_code = job.error_message = None
        append_event(
            session,
            job,
            stage="exporting",
            progress=job.progress,
            message=("Repairing the SOG path using the original PLY and MP4; "
                     f"exporting and publishing on GPU {settings.worker_gpu_id} only"),
            kind="stage",
        )
        session.commit()
    runner = PipelineRunner(
        settings, factory, preset_override=OOOSplatPreset.for_job(preset_name)
    )
    final_status = "failed"
    try:
        runner._publish_artifacts(job_id, job_dir, preset_name, runner.preset_override)
        final_status = "completed"
    except JobCancelled:
        final_status = "cancelled"
        raise
    except Exception as error:
        with factory() as session:
            job = session.get(Job, job_id)
            job.error_code = "export_repair_failed"
            job.error_message = str(error)[-4000:]
            session.commit()
        raise
    finally:
        with closing(sqlite3.connect(queue.database)) as db:
            db.execute(
                "UPDATE processing_segments SET status=?, finished=? WHERE job_id=?",
                (final_status, time.time(), job_id),
            )
            db.commit()
        with factory() as session:
            job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
            job.status = job.stage = final_status
            job.process_pid = None
            job.completed_at = utcnow()
            if final_status == "completed":
                job.progress = job.stage_progress = 100.0
            append_event(
                session,
                job,
                stage=final_status,
                progress=job.progress,
                message="SOG export and publication for the original model completed"
                if final_status == "completed"
                else "SOG repair did not complete",
                kind="stage",
            )
            session.commit()
    return {"job_id": job_id, "status": final_status, "retrained": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--gpu", type=int, choices=range(8), required=True)
    parser.add_argument("--job-id", required=True)
    args = parser.parse_args()
    if len(args.job_id) != 32 or any(c not in "0123456789abcdef" for c in args.job_id):
        raise ValueError("invalid job ID")
    os.environ["GPU"] = str(args.gpu)
    settings = experiment_settings(args.repo.resolve(), args.gpu, online=True)
    factory = create_session_factory(create_database_engine(settings))
    print(json.dumps(repair(settings, factory, args.job_id)), flush=True)


if __name__ == "__main__":
    main()
