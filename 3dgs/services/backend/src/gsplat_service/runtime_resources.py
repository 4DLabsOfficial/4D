"""Cross-process FIFO resource admission, with kernel-owned crash recovery.

These are CPU/IO admission slots, NOT GPU loans. Existing whole-job GPU leases
and systemd cancellation remain authoritative. A process owns its ticket flock;
dead tickets cannot block the queue after coordinator or child termination.
"""

from __future__ import annotations

import fcntl
import os
import signal
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


def process_start(pid):
    try:
        fields = Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        return None if fields[0] == "Z" else boot + ":" + fields[19]
    except (OSError, ValueError, IndexError):
        return None


def owner_alive(pid, started):
    return pid is not None and started is not None and process_start(pid) == str(started)


@contextmanager
def interruptible_wait():
    """SIGTERM must unwind the waiting owner, not leave an infinite wait row.

    SIGKILL cannot be caught; readers therefore also validate owner identity and
    refuse to invent a terminal duration when its completion record is absent.
    Existing child/work signal handlers are restored before work starts.
    """
    previous = {}
    if threading.current_thread() is threading.main_thread():

        def stop(signum, _frame):
            raise SystemExit(128 + signum)

        for signum in (signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(signum, stop)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def wait_record(database, job_id, token, phase, *, finish=False):
    if database is None:
        return
    with sqlite3.connect(database, timeout=20) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS runtime_waits (token TEXT PRIMARY KEY, "
            "job_id TEXT NOT NULL, phase TEXT NOT NULL, "
            "started REAL NOT NULL, finished REAL)"
        )
        columns = {r[1] for r in db.execute("PRAGMA table_info(runtime_waits)")}
        for name, kind in (("owner_pid", "INTEGER"), ("owner_start", "TEXT")):
            if name not in columns:
                db.execute(f"ALTER TABLE runtime_waits ADD COLUMN {name} {kind}")
        if finish:
            db.execute(
                "UPDATE runtime_waits SET finished=? WHERE token=? AND finished IS NULL",
                (time.time(), token),
            )
        else:
            db.execute(
                "INSERT INTO runtime_waits "
                "(token,job_id,phase,started,finished,owner_pid,owner_start) "
                "VALUES (?,?,?,?,NULL,?,?)",
                (token, job_id, phase, time.time(), os.getpid(), process_start(os.getpid())),
            )


def live_ticket(path):
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)


@contextmanager
def slot(
    root,
    phase,
    limit,
    *,
    job_id,
    priority_ns=0,
    database=None,
    checkpoint=lambda: None,
    on_wait=lambda: None,
):
    if phase not in {"download", "sfm", "preparation"} or not 1 <= limit <= 6:
        raise ValueError("invalid bounded runtime resource")
    root = Path(root) / phase
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    token = uuid.uuid4().hex
    ticket = root / f"{int(priority_ns):020d}-{time.time_ns():020d}-{token}.ticket"
    owner = os.open(ticket, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    fcntl.flock(owner, fcntl.LOCK_EX)
    held = None
    waiting = False
    try:
        with interruptible_wait():
            while held is None:
                checkpoint()
                with (root / "admission.lock").open("a") as guard:
                    fcntl.flock(guard, fcntl.LOCK_EX)
                    older = any(
                        p < ticket and live_ticket(p) for p in sorted(root.glob("*.ticket"))
                    )
                    if not older:
                        for i in range(limit):
                            fd = os.open(root / f"slot-{i}.lock", os.O_RDWR | os.O_CREAT, 0o600)
                            try:
                                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                held = fd
                                break
                            except BlockingIOError:
                                os.close(fd)
                if held is None:
                    if not waiting:
                        wait_record(database, job_id, token, phase)
                        waiting = True
                        on_wait()
                    time.sleep(0.1)
            if waiting:
                wait_record(database, job_id, token, phase, finish=True)
                waiting = False
        # Already-running owners no longer participate in the WAITING FIFO.
        ticket.unlink()
        yield
    finally:
        try:
            if waiting:
                wait_record(database, job_id, token, phase, finish=True)
        finally:
            if held is not None:
                os.close(held)
            os.close(owner)
            ticket.unlink(missing_ok=True)


@contextmanager
def environment_slot(environment, phase, **kwargs):
    root = environment.get("SPLAT_RUNTIME_RESOURCE_ROOT")
    if not root or environment.get("SPLAT_RUNTIME_RESOURCE_OWNED") == phase:
        yield
        return
    limit = int(environment[f"SPLAT_RUNTIME_{phase.upper()}_SLOTS"])
    with slot(
        root,
        phase,
        limit,
        job_id=environment.get("JOB_ID", "private"),
        priority_ns=int(environment.get("SPLAT_RUNTIME_PRIORITY_NS", "0")),
        database=environment.get("SPLAT_RUNTIME_TIMING_DB"),
        **kwargs,
    ):
        yield
