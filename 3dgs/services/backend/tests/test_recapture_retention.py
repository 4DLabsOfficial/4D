import pytest
from test_recapture_cache import fixture

from gsplat_service.config import Settings
from gsplat_service.database import (
    create_database_engine,
    create_session_factory,
    initialize_database,
)
from gsplat_service.models import ExternalJob, Job, Upload
from gsplat_service.recapture_cache import latest, promote, source, stage, validate_selection
from gsplat_service.recapture_retention import GRACE_SECONDS, maintain
from gsplat_service.recapture_runtime import read, save
from gsplat_service.schemas import ExternalRecapture


@pytest.fixture
def setup(tmp_path):
    settings = Settings(
        data_root=tmp_path, recapture_enabled=True, database_url=f"sqlite:///{tmp_path}/state.db"
    )
    engine = create_database_engine(settings)
    initialize_database(engine)
    factory = create_session_factory(engine)
    fixture(settings, "original", dataset=300)
    promote(settings, "original")
    yield settings, factory
    engine.dispose()


def published(factory, identity, dataset, status="completed", callback="success"):
    with factory() as db:
        db.add(
            Upload(
                id=identity,
                owner="platform",
                filename="input.zip",
                extension=".zip",
                content_type="application/zip",
                size_bytes=1,
            )
        )
        db.flush()
        db.add(
            Job(id=identity, owner="platform", upload_id=identity, preset="balanced", status=status)
        )
        db.flush()
        db.add(
            ExternalJob(
                platform_job_id="platform-" + identity,
                internal_job_id=identity,
                dataset_id=str(dataset),
                dataset_name="test",
                status=status,
                callback_status=callback,
            )
        )
        db.commit()


def child(settings, factory, identity, dataset, sequence, *, promote_it=True):
    fixture(settings, identity, identity.encode(), sequence, dataset)
    # Replace this test fixture's not-yet-published stage with explicit ancestry.
    path = settings.data_root / "recapture/sources" / identity / "manifest.json"
    item = read(path)
    item.update(root_source_job_id="original", root_dataset_id=300, is_recapture=True)
    save(path, item)
    save(
        settings.jobs_dir / identity / "summary.json", {"recapture": {"source_job_id": "original"}}
    )
    published(factory, identity, dataset)
    if promote_it:
        promote(settings, identity)


def test_every_recapture_starts_from_original(setup):
    settings, factory = setup
    child(settings, factory, "child1", 301, 2)
    child(settings, factory, "child2", 302, 3)
    assert latest(settings, 301)["source_job_id"] == "original"
    assert latest(settings, 302)["dataset_id"] == 300
    assert (
        validate_selection(
            settings, ExternalRecapture(source_dataset_id=300, source_job_id="original")
        )["source_job_id"]
        == "original"
    )
    with pytest.raises(ValueError, match="original reconstruction"):
        validate_selection(
            settings, ExternalRecapture(source_dataset_id=301, source_job_id="child1")
        )
    assert read(settings.data_root / "recapture/roots/300.json")["latest_source_job_id"] == "child2"


def test_quarantine_then_grace_period_purge_preserves_original_latest_and_audit(setup):
    settings, factory = setup
    child(settings, factory, "child1", 301, 2)
    child(settings, factory, "child2", 302, 3)
    plan = maintain(settings, factory, dry_run=True, now=100)
    assert plan["quarantined"] == ["child1"]
    assert (settings.jobs_dir / "child1").is_dir()
    result = maintain(settings, factory, now=100)
    assert result["quarantined"] == ["child1"]
    payload = settings.data_root / "recapture/quarantine/child1/payload"
    assert payload.is_dir() and not (settings.jobs_dir / "child1").exists()
    assert source(settings, "original")["model_sha256"]
    assert source(settings, "child2")["model_sha256"]
    with pytest.raises(ValueError):
        source(settings, "child1")
    assert maintain(settings, factory, now=100 + GRACE_SECONDS - 1)["purged"] == []
    assert maintain(settings, factory, now=100 + GRACE_SECONDS)["purged"] == ["child1"]
    assert not payload.exists()
    assert (payload.parent / "retirement.json").is_file()
    with factory() as db:
        assert db.get(Job, "child1").status == "completed"


def test_failed_new_publication_and_running_jobs_cannot_remove_previous_success(setup):
    settings, factory = setup
    child(settings, factory, "child1", 301, 2)
    child(settings, factory, "unpublished", 302, 3, promote_it=False)
    assert maintain(settings, factory)["quarantined"] == []
    child(settings, factory, "child3", 303, 4)
    published(factory, "active", 304, status="running", callback=None)
    assert maintain(settings, factory)["deferred"] == "jobs_active"
    assert (settings.jobs_dir / "child1").is_dir()


def test_late_old_completion_does_not_retire_newer_success(setup):
    settings, factory = setup
    child(settings, factory, "newer", 302, 30)
    child(settings, factory, "older", 301, 20)
    result = maintain(settings, factory)
    assert result["quarantined"] == ["older"]
    assert read(settings.data_root / "recapture/roots/300.json")["latest_source_job_id"] == "newer"


def test_legacy_chain_is_resolved_and_protected_until_replaced(setup):
    settings, factory = setup
    child(settings, factory, "child1", 301, 2)
    child(settings, factory, "child2", 302, 3)
    path = settings.data_root / "recapture/sources/child2/manifest.json"
    item = read(path)
    for key in ("root_source_job_id", "root_dataset_id", "is_recapture", "retention_policy"):
        item.pop(key)
    save(path, item)
    save(settings.jobs_dir / "child2/summary.json", {"recapture": {"source_job_id": "child1"}})
    assert latest(settings, 302)["source_job_id"] == "original"
    assert maintain(settings, factory)["quarantined"] == []
    child(settings, factory, "root_based", 303, 4)
    assert set(maintain(settings, factory)["quarantined"]) == {"child1", "child2"}


def test_unregistered_directories_and_failed_callbacks_never_cleaned(setup):
    settings, factory = setup
    child(settings, factory, "child1", 301, 2)
    child(settings, factory, "child2", 302, 3)
    other = settings.jobs_dir / "unregistered"
    other.mkdir()
    (other / "precious").write_bytes(b"keep")
    with factory() as db:
        db.get(ExternalJob, "platform-child1").callback_status = "failed"
        db.commit()
    assert maintain(settings, factory)["quarantined"] == []
    assert (other / "precious").read_bytes() == b"keep"


def test_stage_records_root_and_rejects_child_selection(setup):
    settings, factory = setup
    child(settings, factory, "child1", 301, 2)
    fixture(settings, "new", dataset=302)
    (settings.data_root / "recapture/sources/new/manifest.json").unlink()
    selected = ExternalRecapture(source_dataset_id=300, source_job_id="original")
    item = stage(
        settings,
        "new",
        settings.jobs_dir / "new",
        dataset_id=302,
        platform_job_id="p",
        sequence=3,
        selection=selected,
    )
    assert item["is_recapture"] and item["root_source_job_id"] == "original"
    with pytest.raises(ValueError, match="original reconstruction"):
        stage(
            settings,
            "new",
            settings.jobs_dir / "new",
            dataset_id=302,
            platform_job_id="p",
            sequence=3,
            selection=ExternalRecapture(source_dataset_id=301, source_job_id="child1"),
        )
