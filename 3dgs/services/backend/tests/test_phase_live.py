"""Exercise release gates with synthetic payloads only."""

from contextlib import nullcontext
import json
import sqlite3
from types import SimpleNamespace as NS
import pytest

from gsplat_service.publication_cleanup import schedule, sweep
from gsplat_service.external_protocol import ExternalJobIO
from gsplat_service.phase_scheduling.lease import slot
from gsplat_service.phase_scheduling.validate import cohort
from gsplat_service.phase_scheduling.hardware import VIDEO_STAGES


@pytest.fixture
def item(tmp_path):
    native = "a" * 32
    settings = NS(data_root=tmp_path, jobs_dir=tmp_path / "jobs", recapture_enabled=False)
    job = NS(
        status="completed",
        process_pid=None,
        cancel_requested=False,
        external_job=NS(platform_job_id="test", status="completed", callback_status="success"),
    )
    folder = settings.jobs_dir / native
    folder.mkdir(parents=True)
    (folder / "model.ply").write_bytes(b"model")

    def factory():
        return nullcontext(NS(get=lambda *args: job))

    return settings, factory, job, folder


def test_broker_ack(item, monkeypatch):
    settings, factory, job, folder = item
    outbox = settings.data_root / "outbox.sqlite"
    monkeypatch.setenv("SPLAT_PHASE_OUTBOX", str(outbox))
    schedule(settings, factory, folder.name, "rocketmq")
    assert folder.exists() and not outbox.exists()
    with sqlite3.connect(outbox) as db:
        db.execute("CREATE TABLE jobs(id,external_id,sent,result)")
        db.execute("CREATE TABLE cancellations(id)")
        result = json.dumps(dict(job_id="test", external_job_id=folder.name, status="success"))
        db.execute("INSERT INTO jobs VALUES('test',?,0,?)", (folder.name, result))
        db.commit()
        sweep(settings, factory)
        assert folder.exists()
        db.execute("UPDATE jobs SET sent=1")
        db.execute("INSERT INTO cancellations VALUES('test')")
        db.commit()
        sweep(settings, factory)
        assert folder.exists()
        db.execute("DELETE FROM cancellations")
        db.commit()
    sweep(settings, factory)
    assert not folder.exists()
    sweep(settings, factory)


@pytest.mark.parametrize("field", ["running", "failed", "callback", "pid", "recapture", "unknown"])
def test_retained(item, field):
    settings, factory, job, folder = item
    if field in ("running", "failed"):
        job.status = field
    if field == "callback":
        job.external_job.callback_status = "failed"
    if field == "pid":
        job.process_pid = 123
    settings.recapture_enabled = field == "recapture"
    schedule(settings, factory, folder.name, "unknown" if field == "unknown" else "http")
    sweep(settings, factory)
    assert (folder / "model.ply").exists()


def test_retry(item, monkeypatch):
    settings, factory, job, folder = item
    historical = folder.with_name("b" * 32)
    historical.mkdir()
    with monkeypatch.context() as patch:

        def unavailable(path):
            raise OSError()

        patch.setattr(ExternalJobIO, "purge_workspace", unavailable)
        schedule(settings, factory, folder.name, "http")
    assert folder.exists() and job.status == "completed"
    sweep(settings, factory)
    assert historical.exists() and not folder.exists()


def test_no_retrospective_cleanup_or_links(item):
    settings, factory, job, folder = item
    actual = folder.rename(folder.with_name("historical"))
    folder.symlink_to(actual)
    schedule(settings, factory, folder.name, "http")
    assert (actual / "model.ply").is_file()


def test_legacy_lease(monkeypatch):
    monkeypatch.delenv("SPLAT_PHASE_SOCKET", raising=False)
    monkeypatch.setenv("GPU", "2")
    with slot("training") as gpu:
        assert gpu == "2"


@pytest.mark.parametrize("count", [1, 2, 4, 6, 8])
def test_pressure_inputs(tmp_path, count):
    import hashlib

    video = tmp_path / "a"
    video.write_bytes(b"a")
    rec = dict(path=str(video), sha256=hashlib.sha256(b"a").hexdigest())
    path = tmp_path / "manifest"
    path.write_text(json.dumps({"10": rec, "12": rec}))
    if not hasattr(hashlib, "file_digest"):
        pytest.skip("Production uses Python 3.12")
    assert len(cohort(path, count)) == count * 8
    assert len(VIDEO_STAGES) == 15
    video.write_bytes(b"changed")
    with pytest.raises(ValueError):
        cohort(path, count)
