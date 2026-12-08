from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Artifact, Job, JobEvent

TERMINAL_JOB_STATUSES = {"completed", "failed", "cancelled"}


def new_id() -> str:
    return uuid.uuid4().hex


def append_event(
    session: Session,
    job: Job,
    *,
    stage: str,
    progress: float,
    message: str,
    stage_progress: float | None = None,
    kind: str = "progress",
    level: str = "info",
) -> JobEvent:
    job.event_sequence = (job.event_sequence or 0) + 1
    event = JobEvent(
        job_id=job.id,
        sequence=job.event_sequence,
        kind=kind,
        level=level,
        stage=stage,
        progress=max(0.0, min(100.0, progress)),
        stage_progress=(None if stage_progress is None else max(0.0, min(100.0, stage_progress))),
        message=message[:4000],
    )
    session.add(event)
    job.stage = stage
    job.progress = event.progress
    job.stage_progress = event.stage_progress
    return event


def add_artifact(
    session: Session,
    job: Job,
    *,
    kind: str,
    filename: str,
    path: str,
    content_type: str,
    size_bytes: int,
    sha256: str,
) -> Artifact:
    artifact = session.scalar(
        select(Artifact).where(Artifact.job_id == job.id, Artifact.kind == kind)
    )
    if artifact is None:
        artifact = Artifact(id=new_id(), job_id=job.id, kind=kind)
        session.add(artifact)
    artifact.filename = filename
    artifact.path = path
    artifact.content_type = content_type
    artifact.size_bytes = size_bytes
    artifact.sha256 = sha256
    return artifact
