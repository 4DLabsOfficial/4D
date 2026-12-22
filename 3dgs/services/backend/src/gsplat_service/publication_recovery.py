"""Secret-free output manifests and operator-only publication recovery.

No GPU, training, input download, queue admission, or new platform job is used.
Upload/callback credentials stay in the existing protected external-job row.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from sqlalchemy import select

from .models import ExternalJob, Job, utcnow
from .repository import append_event
from .stage4_process import write_json


def write_manifest(root, job_id, contract_id, dataset_id, metadata, summary_path):
    root = Path(root).resolve()
    artifacts = {}
    for role, item in metadata.items():
        path = Path(item["path"]).resolve(strict=True)
        if not path.is_relative_to(root):
            raise ValueError("publication output must be inside its own job directory")
        artifacts[role] = {
            "path": str(path.relative_to(root)),
            "bytes": item["file_size"],
            "md5": item["content_md5"],
        }
    summary = Path(summary_path).resolve()
    if not summary.is_relative_to(root):
        raise ValueError("publication summary must be inside its own job directory")
    write_json(
        root / "publish-recovery.json",
        {
            "version": 1,
            "job_id": job_id,
            "contract_job_id": contract_id,
            "dataset_id": dataset_id,
            "artifacts": artifacts,
            "summary": str(summary.relative_to(root)),
        },
    )


def load_manifest(root: Path, job_id: str, contract_id: str, dataset_id: str):
    root = root.resolve(strict=True)
    body = json.loads((root / "publish-recovery.json").read_text())
    if (
        body.get("version") != 1
        or body.get("job_id") != job_id
        or body.get("contract_job_id") != contract_id
        or body.get("dataset_id") != dataset_id
        or set(body.get("artifacts", {})) != {"gaussian_ply", "gaussian_sog", "preview_video"}
    ):
        raise ValueError("publication manifest does not belong to this exact job")
    files = {}
    for role, item in body["artifacts"].items():
        path = (root / item["path"]).resolve(strict=True)
        if (
            not path.is_relative_to(root)
            or not path.is_file()
            or path.stat().st_size != item["bytes"]
        ):
            raise ValueError("retained output path or size is invalid")
        digest = hashlib.md5(usedforsecurity=False)
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != item["md5"]:
            raise ValueError("retained output MD5 changed; refusing to publish")
        files[role] = path
    summary = (root / body["summary"]).resolve(strict=True)
    if not summary.is_relative_to(root):
        raise ValueError("retained summary escaped its job directory")
    return files, summary


def retry_publication(settings, factory, lookup: str, *, fresh_request=None):
    from datetime import datetime, timezone

    from .external_protocol import (
        ExternalCallbackDeliveryError,
        ExternalJobIO,
        _utc,
        validate_external_request,
    )

    with factory() as session:
        external = session.scalar(
            select(ExternalJob).where(
                (ExternalJob.platform_job_id == lookup) | (ExternalJob.internal_job_id == lookup)
            )
        )
        if external is None:
            raise ValueError("external job not found")
        job_id = external.internal_job_id
    if not re.fullmatch("[a-f0-9]{32}", job_id):
        raise ValueError("invalid internal job ID")
    lock_path = settings.data_root / "locks" / f"publish-{job_id}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with factory() as session:
            external = session.scalar(
                select(ExternalJob).where(ExternalJob.internal_job_id == job_id)
            )
            job = session.get(Job, job_id)
            if job.status == "completed":
                return {"job_id": job_id, "status": "completed", "already_completed": True}
            if job.status != "failed" or job.cancel_requested:
                raise ValueError("only a failed, non-cancelled publication can be recovered")
            latest = session.scalar(
                select(ExternalJob)
                .where(ExternalJob.dataset_id == external.dataset_id)
                .order_by(ExternalJob.created_at.desc())
            )
            if latest.platform_job_id != external.platform_job_id:
                raise ValueError("a newer reconstruction exists; refusing to overwrite it")
            if fresh_request is not None:
                validate_external_request(settings, fresh_request)
                if (
                    fresh_request.job_id != external.platform_job_id
                    or fresh_request.dataset_key != external.dataset_id
                ):
                    raise ValueError("fresh credentials must belong to this exact platform job")
                external.request_json = fresh_request.model_dump_json()
                session.commit()
            if external.request_json is None:
                raise ValueError(
                    "publication credentials unavailable; provide a fresh request through stdin"
                )
            contract_id, dataset_id, started_at = (
                external.platform_job_id,
                external.dataset_id,
                job.started_at,
            )
        io = ExternalJobIO(settings, factory)
        request = io.request_for_job(job_id)
        if request is None or (
            request.expires_at is not None and _utc(request.expires_at) <= datetime.now(timezone.utc)
        ):
            raise ValueError(
                "publication credentials expired; provide a fresh request through stdin"
            )
        root = settings.jobs_dir / job_id
        if not (root / "publish-recovery.json").is_file():
            root = settings.data_root / "publication-recovery" / job_id
        files, summary = load_manifest(root, job_id, contract_id, dataset_id)
        # Reuse the original contract and validated bytes, never train again.
        with factory() as session:
            job = session.get(Job, job_id)
            if job is None or job.status != "failed" or job.cancel_requested:
                raise ValueError("publication was cancelled or changed during validation")
            job.status, job.stage = "running", "exporting"
            job.process_pid, job.completed_at = os.getpid(), None
            job.error_code = job.error_message = None
            append_event(
                session,
                job,
                stage="exporting",
                progress=job.progress,
                message="Re-uploading retained artifacts without retraining",
                kind="stage",
            )
            session.commit()
        try:
            # The alternate root is used only by the legacy-job safety copy.
            # Restore no raw video/dataset and never invoke a reconstruction.
            if root != settings.jobs_dir / job_id:
                import shutil

                target = settings.jobs_dir / job_id
                target.mkdir(parents=True, exist_ok=True)
                copied = {}
                for role, path in files.items():
                    output = target / path.name
                    shutil.copy2(path, output)
                    copied[role] = output
                destination_summary = target / "summary.json"
                shutil.copy2(summary, destination_summary)
                files, summary = copied, destination_summary
            io.publish(job_id, files, started_at=started_at, summary_path=summary)
        except Exception as error:
            from .pipeline import JobCancelled

            with factory() as session:
                job = session.get(Job, job_id)
                cancelled = isinstance(error, JobCancelled) or job.cancel_requested
                if cancelled:
                    job.status = job.stage = "cancelled"
                    job.process_pid, job.completed_at = None, utcnow()
                    external = session.scalar(
                        select(ExternalJob).where(ExternalJob.internal_job_id == job_id)
                    )
                    external.status, external.request_json = "cancelled", None
                    session.commit()
                    return {"job_id": job_id, "status": "cancelled", "training_restarted": False}
            if not isinstance(error, ExternalCallbackDeliveryError):
                try:
                    io.callback_failure(job_id, error, preserve_request=True)
                except Exception:
                    pass
            with factory() as session:
                job = session.get(Job, job_id)
                job.status = job.stage = "failed"
                job.process_pid, job.completed_at = None, utcnow()
                job.error_code = "output_upload_failed"
                job.error_message = str(error)[:2000]
                append_event(
                    session,
                    job,
                    stage="failed",
                    progress=job.progress,
                    message=job.error_message,
                    kind="stage",
                    level="error",
                )
                session.commit()
            raise
        with factory() as session:
            job = session.get(Job, job_id)
            job.status = job.stage = "completed"
            job.progress = job.stage_progress = 100
            job.process_pid, job.completed_at = None, utcnow()
            job.error_code = job.error_message = None
            append_event(
                session,
                job,
                stage="completed",
                progress=100,
                message="Retained artifacts uploaded and completion callback succeeded without retraining",
                kind="stage",
            )
            session.commit()
        if settings.recapture_enabled:
            from .recapture_cache import promote, root as cache_root

            if (cache_root(settings) / "sources" / job_id / "manifest.json").is_file():
                try:
                    promote(settings, job_id)
                except (OSError, ValueError, KeyError):
                    # Publication is already acknowledged; do not send a
                    # contradictory failure or discard the retained project.
                    with factory() as session:
                        job = session.get(Job, job_id)
                        append_event(session, job, stage="completed", progress=100,
                            message="Artifacts published and project retained. The recapture cache index still needs review.", level="warning")
                        session.commit()
        else:
            from .publication_cleanup import schedule
            schedule(settings, factory, job_id, request.result_transport)
        return {"job_id": job_id, "status": "completed", "training_restarted": False}


def main():
    from .config import Settings
    from .database import create_database_engine, create_session_factory
    from .ooosplat_experiment import ENV_FILES
    from .schemas import ExternalJobRequest

    parser = argparse.ArgumentParser(
        description="Retry retained publication without a GPU or retraining"
    )
    parser.add_argument("--job-id", required=True)
    parser.add_argument(
        "--request-stdin",
        action="store_true",
        help="Fresh complete platform request, never passed as a shell argument",
    )
    args = parser.parse_args()
    settings = Settings(_env_file=ENV_FILES)
    factory = create_session_factory(create_database_engine(settings))
    try:
        fresh = (
            ExternalJobRequest.model_validate_json(sys.stdin.read()) if args.request_stdin else None
        )
        print(json.dumps(retry_publication(settings, factory, args.job_id, fresh_request=fresh)))
    except Exception as error:
        # In particular, Pydantic's full validation error can echo input tokens.
        message = str(error) if type(error) is ValueError else None
        print(
            json.dumps(
                {"status": "failed", "error_type": type(error).__name__, "message": message}
            ),
            file=sys.stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
