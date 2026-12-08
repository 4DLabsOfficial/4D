import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import sqlite3
import time

import pytest

from gsplat_service.source_reuse import SourceReuse


def fixture(tmp_path):
    jobs = tmp_path / "jobs"
    first, second = [jobs / name / "source/input.mp4" for name in ("first", "second")]
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    payload = b"original camera bytes" * 100
    first.write_bytes(payload)
    scope = {"dataset": "307", "size": len(payload),
             "md5": hashlib.md5(payload).hexdigest()}
    return SourceReuse(tmp_path / "index", jobs), first, second, payload, scope


def test_reuses_only_verified_bytes_and_owns_no_payload(tmp_path):
    cache, first, second, payload, scope = fixture(tmp_path)
    hits = []
    sha = cache.get_or_download(scope, second, lambda: pytest.fail("unexpected network"),
                                candidates=[first], on_hit=lambda: hits.append(True))
    assert hits == [True] and sha == hashlib.sha256(payload).hexdigest()
    assert first.read_bytes() == second.read_bytes() == payload
    assert first.stat().st_ino != second.stat().st_ino
    record = json.loads(next(cache.root.glob("*.json")).read_text())
    assert record["path"] == "second/source/input.mp4"
    assert all(p.suffix in {".lock", ".json"} for p in cache.root.iterdir())


@pytest.mark.parametrize("problem", ["missing", "size", "md5", "symlink", "outside"])
def test_invalid_candidate_falls_back_to_verified_download(tmp_path, problem):
    cache, first, second, payload, scope = fixture(tmp_path)
    if problem == "missing": first.unlink()
    elif problem == "size": first.write_bytes(b"bad")
    elif problem == "md5": first.write_bytes(b"x" * len(payload))
    elif problem == "symlink":
        target = tmp_path / "outside.mp4"; target.write_bytes(payload)
        first.unlink(); first.symlink_to(target)
    elif problem == "outside":
        first = tmp_path / "outside.mp4"; first.write_bytes(payload)
    calls = []
    def download():
        calls.append(True); second.write_bytes(payload)
        return hashlib.sha256(payload).hexdigest()
    cache.get_or_download(scope, second, download, candidates=[first])
    assert calls == [True] and second.read_bytes() == payload
    assert not second.with_name("input.mp4.reuse.part").exists()


def test_cancellation_never_becomes_a_cache_miss(tmp_path):
    cache, first, second, payload, scope = fixture(tmp_path)
    class Cancelled(RuntimeError): pass
    def checkpoint(): raise Cancelled()
    with pytest.raises(Cancelled):
        cache.get_or_download(scope, second, lambda: pytest.fail("network after cancel"),
                              candidates=[first], checkpoint=checkpoint)
    assert not second.exists() and not list(cache.root.glob("*.json"))


def test_changed_dataset_does_not_hit_index(tmp_path):
    cache, first, second, payload, scope = fixture(tmp_path)
    cache.get_or_download(scope, second, lambda: pytest.fail("network"), candidates=[first])
    third = second.with_name("input.zip")
    def download():
        third.write_bytes(payload); return hashlib.sha256(payload).hexdigest()
    calls = []
    cache.get_or_download({**scope, "dataset": "other"}, third,
                          lambda: (calls.append(True), download())[1])
    assert calls == [True]


def test_corrupt_index_does_not_disable_normal_download(tmp_path):
    cache, first, second, payload, scope = fixture(tmp_path)
    cache.get_or_download(scope, second, lambda: pytest.fail("network"), candidates=[first])
    next(cache.root.glob("*.json")).write_text("broken")
    third = cache.jobs / "third/source/input.mp4"
    def download():
        third.write_bytes(payload); return hashlib.sha256(payload).hexdigest()
    cache.get_or_download(scope, third, download)
    assert third.read_bytes() == payload


def reuse_waiter(root, jobs, scope, first, second, database, ready):
    cache = SourceReuse(Path(root), Path(jobs))
    ready.set()
    cache.get_or_download(scope, Path(second), lambda: (_ for _ in ()).throw(AssertionError('network')),
                          candidates=[Path(first)], timing_database=database, job_id='rerun')


def test_same_source_lock_wait_is_measured_not_processing_time(tmp_path):
    cache, first, second, payload, scope = fixture(tmp_path)
    context = mp.get_context('spawn')
    ready = context.Event()
    database = tmp_path / 'queue.db'
    process = context.Process(target=reuse_waiter, args=(cache.root, cache.jobs, scope, first,
                              second, database, ready))
    try:
        with cache.locked(scope):
            process.start()
            assert ready.wait(8)
            deadline = time.monotonic()+8
            while time.monotonic()<deadline:
                if database.exists():
                    with sqlite3.connect(database) as db:
                        tables=db.execute("SELECT name FROM sqlite_master WHERE name='runtime_waits'").fetchall()
                        if tables and db.execute('SELECT COUNT(*) FROM runtime_waits').fetchone()[0]:break
                time.sleep(.02)
            else:pytest.fail('No real source-lock wait recorded')
            time.sleep(.25)
        process.join(8)
        assert process.exitcode==0 and second.read_bytes()==payload
        with sqlite3.connect(database) as db:
            waits=db.execute('SELECT job_id,phase,started,finished FROM runtime_waits').fetchall()
        assert len(waits)==1
        job_id,phase,start,end=waits[0]
        assert (job_id,phase)==('rerun','source_reuse') and end-start>=.25
    finally:
        if process.is_alive():process.kill()
        process.join(5)


def test_source_lock_cancellation_closes_wait_but_never_downloads(tmp_path):
    cache, first, second, payload, scope = fixture(tmp_path)
    database=tmp_path/'queue.db'
    class Cancelled(RuntimeError):pass
    ticks=[]
    def checkpoint():
        ticks.append(1)
        if len(ticks)>1:raise Cancelled('source preparation cancelled')
    with cache.locked(scope):
        with pytest.raises(Cancelled):
            cache.get_or_download(scope,second,lambda:pytest.fail('network after cancellation'),
                candidates=[first],checkpoint=checkpoint,timing_database=database,job_id='cancel')
    with sqlite3.connect(database) as db:
        assert db.execute('SELECT finished FROM runtime_waits').fetchone()[0] is not None
    assert not second.exists()


def test_immediate_reuse_does_not_invent_a_wait(tmp_path):
    cache,first,second,payload,scope=fixture(tmp_path)
    database=tmp_path/'queue.db'
    cache.get_or_download(scope,second,lambda:pytest.fail('network'),candidates=[first],
                          timing_database=database,job_id='immediate')
    assert not database.exists() and second.read_bytes()==payload


def test_source_wait_ledger_failure_still_releases_real_flock(tmp_path,monkeypatch):
    import fcntl
    import gsplat_service.source_reuse as source
    import gsplat_service.runtime_resources as resources
    cache,first,second,payload,scope=fixture(tmp_path)
    flock=fcntl.flock;calls=[]
    def block_once(fd,operation):
        if not calls:
            calls.append(True);raise BlockingIOError()
        return flock(fd,operation)
    monkeypatch.setattr(source.fcntl,'flock',block_once)
    def fail_finish(*args,**kwargs):
        if kwargs.get('finish'):raise sqlite3.OperationalError('timing unavailable')
    monkeypatch.setattr(resources,'wait_record',fail_finish)
    with pytest.raises(sqlite3.OperationalError,match='timing unavailable'):
        with cache.locked(scope,timing_database=tmp_path/'timing.db'):
            pytest.fail('ledger failure is explicit')
    with next(cache.root.glob('*.lock')).open('a') as probe:
        flock(probe.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
