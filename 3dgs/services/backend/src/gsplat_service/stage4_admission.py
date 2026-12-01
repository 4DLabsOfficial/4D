"""Atomic API admission and ordered, idempotent delivery to the stage queue."""

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from .models import Job, Stage4Admission, utcnow
from .stage4_scheduler import SCENE_STAGES, SchedulerStore


def record_admission(session: Session, job: Job) -> Stage4Admission:
    # Postgres sequences alone do not impose commit order. Serialize admission
    # transactions; SQLite serializes write transactions itself. This ensures
    # a younger committed admission cannot overtake an invisible older one.
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(73420404)"))
    record = Stage4Admission(job=job)
    session.add(record)
    return record


def deliver_admissions(
    factory: sessionmaker, store: SchedulerStore, limit: int = 100, stages=SCENE_STAGES,
) -> int:
    """Run inside the coordinator leadership lock, before stage claims.

    Crash after SQLite submission but before outbox acknowledgement is safe:
    submit is idempotent and retains the original API acceptance sequence.
    A failure stops delivery, rather than jumping over an earlier job.
    """
    delivered = 0
    with factory() as session:
        rows = session.scalars(
            select(Stage4Admission).where(Stage4Admission.delivered_at.is_(None))
            .order_by(Stage4Admission.sequence).limit(limit)
        ).all()
        for row in rows:
            store.submit(row.job_id, stages=stages, queue_sequence=row.sequence)
            job = session.get(Job, row.job_id)
            if job is None or job.cancel_requested or job.status == "cancelled":
                store.cancel(row.job_id)
            row.delivered_at = utcnow()
            session.commit()
            delivered += 1
    return delivered
