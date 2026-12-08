"""Read-only stage wall-clock accounting; overlapping work counts only once."""

from __future__ import annotations

import math
import sqlite3
import time
from contextlib import closing
from datetime import timezone
from pathlib import Path

from .schemas import JobTimingRead, ProcessingPhaseRead
from .processing_phases import PHASES, phase_boundaries, phase_breakdown, phase_for_stage
from .runtime_resources import owner_alive


def _timestamp(value):
    if value is None:
        return None
    return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()


def stage_timing(job, rows, *, now: float, never_launched=frozenset(), waits=(), events=(), phases=()) -> JobTimingRead:
    created = _timestamp(job.created_at)
    end = min(now, _timestamp(job.completed_at) or now)
    total = max(0.0, end - created)
    intervals = []
    # The scheduler stores only the latest attempt. Never invent the lost
    # duration of an earlier retry, nor count a stale/suspect lease forever.
    for row in rows:
        missing_attempts = range(1, row["attempt"])
        if row["status"] == "suspect" or any(
            (row["stage"], attempt) not in never_launched for attempt in missing_attempts
        ):
            return JobTimingRead(total_seconds=total)
        start, finish = row["started"], row["finished"]
        if start is None:
            continue
        if finish is None:
            if row["status"] != "running":
                return JobTimingRead(total_seconds=total)
            finish = end
        if not math.isfinite(start) or not math.isfinite(finish) or finish < start:
            return JobTimingRead(total_seconds=total)
        start, finish = max(created, start), min(end, finish)
        if finish > start:
            intervals.append((start, finish))
    # Subtract admission waits from work intervals before taking the union.
    # Waiting for CPU/IO must not be relabelled as actual algorithm time.
    for wait in waits:
        start, finish = wait["started"], wait["finished"]
        if finish is None and (job.completed_at is not None or not wait.get("owner_alive", False)):
            # An orphaned/missing wait ending is UNKNOWN, not a wait lasting
            # until job completion. Never subtract the subsequent real work.
            return JobTimingRead(total_seconds=total)
        finish = end if finish is None else min(end, finish)
        if not math.isfinite(start) or not math.isfinite(finish) or finish < start:
            return JobTimingRead(total_seconds=total)
        trimmed = []
        for a, b in intervals:
            if finish <= a or start >= b:
                trimmed.append((a, b))
            else:
                if a < start:
                    trimmed.append((a, start))
                if finish < b:
                    trimmed.append((finish, b))
        intervals = trimmed
    seconds = 0.0
    previous_end = created
    for start, finish in sorted(intervals):
        seconds += max(0.0, finish - max(start, previous_end))
        previous_end = max(previous_end, finish)
    measured = []
    incomplete = False
    for value in phases:
        value = dict(value)
        if value["finished"] is None:
            if job.completed_at is not None or not value.get("owner_alive", False):
                incomplete = True
                continue  # Never extend an orphan phase to job completion.
            value["finished"] = end
        measured.append(value)
    boundaries = phase_boundaries(events, measured) if not incomplete and (events or measured) else []
    current = None
    # An open native span is clipped to the observation time for counting.
    # Look just before that artificial closing point. No measured running
    # phase is returned while waiting or after the last actual interval.
    instant = math.nextafter(end, -math.inf)
    if (getattr(job, "status", None) == "running" and job.completed_at is None
            and any(a <= instant < b for a, b in intervals)):
        phase = next((name for at, name in reversed(boundaries) if at <= instant), None)
        coarse = phase_for_stage(getattr(job, "stage", None))
        if phase and coarse and PHASES[phase][1] == PHASES[coarse][1]:
            current = ProcessingPhaseRead(stage=phase, label=PHASES[phase][0])
    return JobTimingRead(
        processing_seconds=seconds, waiting_seconds=max(0.0, total - seconds),
        total_seconds=total, basis="stage_interval_union",
        stages=phase_breakdown(intervals, events, measured, boundaries=boundaries)
        if not incomplete and (events or measured) else [],
        current_phase=current,
    )


def read_job_timings(path: Path, jobs, *, now: float | None = None, events_by_job=None) -> dict:
    """One bounded snapshot per API response, no DB creation/migration/locks."""
    jobs = list(jobs)
    if not jobs or not path.is_file():
        return {}
    grouped = {}
    receipts = {}
    waiting = {}
    phases = {}
    try:
        with closing(sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2,
        )) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            placeholders = ",".join("?" for _ in jobs)
            rows = db.execute(
                "SELECT job_id,stage,status,attempt,started,finished FROM stage_runs "
                f"WHERE job_id IN ({placeholders})", [job.id for job in jobs],
            ).fetchall()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='runtime_waits'").fetchone():
                columns = {r[1] for r in db.execute("PRAGMA table_info(runtime_waits)")}
                owner_columns = ",owner_pid,owner_start" if {"owner_pid", "owner_start"} <= columns else ""
                for wait in db.execute(
                    "SELECT job_id,started,finished" + owner_columns + " FROM runtime_waits "
                    f"WHERE job_id IN ({placeholders})", [job.id for job in jobs],
                ):
                    measured = dict(wait)
                    measured["owner_alive"] = owner_alive(measured.get("owner_pid"), measured.get("owner_start"))
                    waiting.setdefault(wait["job_id"], []).append(measured)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_phases'").fetchone():
                for phase in db.execute(
                    "SELECT job_id,phase,started,finished,owner_pid,owner_start FROM runtime_phases "
                    f"WHERE job_id IN ({placeholders})", [job.id for job in jobs],
                ):
                    measured = dict(phase)
                    measured["owner_alive"] = owner_alive(measured["owner_pid"], measured["owner_start"])
                    phases.setdefault(phase["job_id"], []).append(measured)
            # An audited export-only repair must not overwrite the original
            # failed execution interval or count the idle repair gap as work.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='processing_segments'").fetchone():
                rows += db.execute(
                    "SELECT job_id,stage,status,attempt,started,finished FROM processing_segments "
                    f"WHERE job_id IN ({placeholders})", [job.id for job in jobs],
                ).fetchall()
            # Optional audited zero-execution receipts. No table creation or
            # migration on the read path; real lost execution remains unknown.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='timing_never_launched'").fetchone():
                for receipt in db.execute(
                    "SELECT job_id,stage,attempt FROM timing_never_launched "
                    f"WHERE job_id IN ({placeholders}) AND evidence_sha256 != ''",
                    [job.id for job in jobs],
                ):
                    receipts.setdefault(receipt["job_id"], set()).add(
                        (receipt["stage"], receipt["attempt"])
                    )
        for row in rows:
            grouped.setdefault(row["job_id"], []).append(row)
    except (OSError, sqlite3.Error):
        return {}
    observed = time.time() if now is None else now
    return {
        job.id: stage_timing(job, grouped[job.id], now=observed,
                            never_launched=receipts.get(job.id, frozenset()),
                            waits=waiting.get(job.id, ()),
                            phases=phases.get(job.id, ()),
                            events=(events_by_job or {}).get(job.id, ()))
        for job in jobs if job.id in grouped
    }
