import multiprocessing as mp
import os
import signal
import sqlite3
from pathlib import Path

from test_job_timing import job, row

from gsplat_service.job_timing import stage_timing
from gsplat_service.runtime_resources import owner_alive, process_start, slot


def waiting(root, ready):
    with slot(
        root, "sfm", 1, job_id="waiting", database=Path(root) / "queue.db", on_wait=ready.set
    ):
        raise AssertionError("Must not acquire the blocked slot")


def test_sigterm_closes_wait_and_sigkill_stays_unknown(tmp_path):
    ctx = mp.get_context("fork")
    for sig in (signal.SIGTERM, signal.SIGKILL):
        folder = tmp_path / str(sig)
        ready = ctx.Event()
        with slot(folder, "sfm", 1, job_id="owner"):
            child = ctx.Process(target=waiting, args=(folder, ready))
            child.start()
            try:
                assert ready.wait(5)
                with sqlite3.connect(folder / "queue.db") as db:
                    before = db.execute(
                        "SELECT owner_pid,owner_start FROM runtime_waits"
                    ).fetchone()
                assert before[0] == child.pid and owner_alive(*before)
                os.kill(child.pid, sig)
                child.join(5)
                assert not child.is_alive()
                with sqlite3.connect(folder / "queue.db") as db:
                    end = db.execute("SELECT finished FROM runtime_waits").fetchone()[0]
                assert (end is not None) == (sig == signal.SIGTERM)
                assert not owner_alive(*before)
            finally:
                if child.is_alive():
                    child.kill()
                    child.join(5)


def test_terminal_or_orphan_wait_is_never_subtracted_to_completion():
    for current in (job(), job(None)):
        bad = stage_timing(
            current,
            [row(110, 170)],
            now=180,
            waits=[{"started": 120, "finished": None, "owner_alive": False}],
        )
        assert bad.basis == "unavailable" and bad.processing_seconds is None
    bad = stage_timing(
        job(),
        [row(110, 170)],
        now=180,
        waits=[{"started": 120, "finished": None, "owner_alive": True}],
    )
    assert bad.processing_seconds is None


def acquire_six(root, ready, release, queue):
    with slot(root, "sfm", 6, job_id=str(os.getpid())):
        queue.put(os.getpid())
        ready.set()
        release.wait(10)


def test_six_real_processes_can_work_at_once(tmp_path):
    ctx = mp.get_context("fork")
    release = ctx.Event()
    queue = ctx.Queue()
    children = []
    try:
        for _ in range(6):
            event = ctx.Event()
            p = ctx.Process(target=acquire_six, args=(tmp_path, event, release, queue))
            p.start()
            children.append((p, event))
        assert all(e.wait(5) for p, e in children)
        assert len({queue.get(timeout=2) for _ in range(6)}) == 6
        assert all(p.is_alive() for p, e in children)
    finally:
        release.set()
        for p, _e in children:
            p.join(5)
            if p.is_alive():
                p.kill()
                p.join(5)


def test_owner_identity_rejects_pid_reuse():
    assert owner_alive(os.getpid(), process_start(os.getpid()))
    assert not owner_alive(os.getpid(), "not-this-process")
