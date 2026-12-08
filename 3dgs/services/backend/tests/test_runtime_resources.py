import multiprocessing as mp
from pathlib import Path
import sqlite3
import time

import pytest

from gsplat_service.runtime_resources import environment_slot, slot
from gsplat_service.job_timing import stage_timing
from test_job_timing import job, row


def take(root, name, priority, ready, leave, acquired):
    with slot(root, "sfm", 1, job_id=name, priority_ns=priority,
              database=Path(root) / "timing.db", on_wait=lambda: ready.set()):
        acquired.put(name)
        ready.set()
        leave.wait(10)


def test_actual_process_fifo_crash_recovery_and_wait_receipts(tmp_path):
    context = mp.get_context("fork")
    acquired = context.Queue()
    events = [context.Event() for _ in range(6)]
    running = []
    try:
        first = context.Process(target=take, args=(tmp_path, "first", 1, events[0], events[1], acquired))
        first.start(); running.append(first)
        assert acquired.get(timeout=5) == "first"
        # Younger arrives first; an older admitted job arriving while BOTH
        # are waiting must still get the next available stage slot.
        young = context.Process(target=take, args=(tmp_path, "young", 3, events[2], events[3], acquired))
        young.start(); running.append(young); assert events[2].wait(5)
        old = context.Process(target=take, args=(tmp_path, "old", 2, events[4], events[5], acquired))
        old.start(); running.append(old); assert events[4].wait(5)
        first.kill(); first.join(5)  # Kernel releases the slot without a heartbeat.
        assert acquired.get(timeout=5) == "old"
        events[5].set(); old.join(5)
        assert acquired.get(timeout=5) == "young"
        events[3].set(); young.join(5)
        assert old.exitcode == young.exitcode == 0
        with sqlite3.connect(tmp_path / "timing.db") as db:
            waits = db.execute("SELECT job_id,started,finished FROM runtime_waits").fetchall()
        assert {r[0] for r in waits} == {"young", "old"}
        assert all(end >= start for _, start, end in waits)
    finally:
        for process in running:
            if process.is_alive(): process.kill()
            process.join(5)


def test_default_is_noop_and_descendant_does_not_deadlock(tmp_path):
    with environment_slot({}, "sfm"):
        pass
    env = {"SPLAT_RUNTIME_RESOURCE_ROOT": str(tmp_path), "SPLAT_RUNTIME_SFM_SLOTS": "1",
           "SPLAT_RUNTIME_RESOURCE_OWNED": "sfm"}
    with slot(tmp_path, "sfm", 1, job_id="parent"):
        with environment_slot(env, "sfm"):
            pass


def test_admission_wait_union_is_not_counted_as_processing():
    waits = [{"started": 120, "finished": 140}, {"started": 130, "finished": 150}]
    result = stage_timing(job(), [row(110, 170)], now=180, waits=waits)
    assert result.processing_seconds == 30 and result.waiting_seconds == 50
    current = stage_timing(job(None), [row(110, None, "running")], now=160,
                           waits=[{"started": 120, "finished": None, "owner_alive": True}])
    assert current.processing_seconds == 10 and current.waiting_seconds == 50


def test_cancelled_wait_is_released_and_finished(tmp_path):
    class Cancelled(RuntimeError): pass
    ticks = []
    def checkpoint():
        ticks.append(1)
        if len(ticks) > 1: raise Cancelled()
    with slot(tmp_path, "sfm", 1, job_id="owner"):
        with pytest.raises(Cancelled):
            with slot(tmp_path, "sfm", 1, job_id="cancel", checkpoint=checkpoint,
                      database=tmp_path / "timing.db"):
                pytest.fail("cannot enter")
    with sqlite3.connect(tmp_path / "timing.db") as db:
        assert db.execute("SELECT finished FROM runtime_waits").fetchone()[0] is not None
    assert not list((tmp_path / "sfm").glob("*.ticket"))


def test_timing_database_failure_cannot_leave_a_live_fifo_ticket(tmp_path,monkeypatch):
    import gsplat_service.runtime_resources as resources
    original=resources.wait_record
    def record(*args,**kwargs):
        if kwargs.get('finish'):raise sqlite3.OperationalError('timing ledger unavailable')
        return original(*args,**kwargs)
    monkeypatch.setattr(resources,'wait_record',record)
    ticks=[]
    def checkpoint():
        ticks.append(1)
        if len(ticks)>1:raise RuntimeError('cancel')
    with slot(tmp_path,'sfm',1,job_id='owner'):
        with pytest.raises(sqlite3.OperationalError,match='timing ledger'):
            with slot(tmp_path,'sfm',1,job_id='waiting',database=tmp_path/'timing.db',checkpoint=checkpoint):
                pytest.fail('cannot enter')
    assert not list((tmp_path/'sfm').glob('*.ticket'))
    with slot(tmp_path,'sfm',1,job_id='next'):
        pass
