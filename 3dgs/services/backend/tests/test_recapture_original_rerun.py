"""Original replacement, child preservation, admission races and real cleanup."""
# ruff: noqa: F811 -- pytest consumes the imported setup fixture by argument name.

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_recapture_cache import fixture
from test_recapture_retention import child, published, setup  # noqa: F401

from gsplat_service.recapture_cache import latest, promote, source, stage, validate_selection
from gsplat_service.recapture_retention import maintain
from gsplat_service.recapture_runtime import read, save
from gsplat_service.schemas import ExternalRecapture


def rebuilt(settings, factory, identity="rebuilt", sequence=10, *, publish=True):
    fixture(settings, identity, b"new original", sequence, 300)
    if publish:
        published(factory, identity, 300)
        promote(settings, identity)


def test_published_original_switches_baseline_and_deletes_old_import_cache(setup):
    settings, factory = setup
    child(settings, factory, "latest-child", 301, 2)
    old_child_sha = source(settings, "latest-child")["model_sha256"]
    rebuilt(settings, factory)
    assert latest(settings, 300)["source_job_id"] == "rebuilt"
    assert latest(settings, 301)["source_job_id"] == "rebuilt"
    plan = maintain(settings, factory, dry_run=True)
    assert plan["deleted_originals"] == ["original"]
    assert (settings.jobs_dir / "original").exists()
    result = maintain(settings, factory)
    assert result["deleted_originals"] == ["original"]
    assert result["purged"] == ["original"]
    assert not (settings.jobs_dir / "original").exists()
    assert not (settings.data_root / "recapture/quarantine/original/payload").exists()
    assert (settings.data_root / "recapture/quarantine/original/retirement.json").is_file()
    assert source(settings, "latest-child")["model_sha256"] == old_child_sha
    assert latest(settings, 301)["source_job_id"] == "rebuilt"
    assert maintain(settings, factory)["purged"] == []


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_failed_or_cancelled_rerun_never_switches_or_deletes_previous(setup, status):
    settings, factory = setup
    child(settings, factory, "latest-child", 301, 2)
    rebuilt(settings, factory, publish=False)
    published(factory, "rebuilt", 300, status=status, callback="failed")
    assert latest(settings, 300)["source_job_id"] == "original"
    assert maintain(settings, factory)["deleted_originals"] == []
    assert source(settings, "latest-child")["status"] == "completed"
    assert source(settings, "original")["status"] == "completed"


@pytest.mark.parametrize("status", ["queued", "running"])
def test_accepted_old_source_pinned_until_job_finishes(setup, status):
    settings, factory = setup
    selected = ExternalRecapture(source_dataset_id=300, source_job_id="original")
    published(factory, "active-child", 302, status=status, callback=None)
    rebuilt(settings, factory)
    with pytest.raises(ValueError, match="pinned original"):
        validate_selection(settings, selected)
    assert (
        validate_selection(settings, selected, require_current=False)["source_job_id"] == "original"
    )
    assert maintain(settings, factory)["deferred"] == "jobs_active"
    assert (settings.jobs_dir / "original").is_dir()


def test_old_source_child_can_complete_without_rolling_baseline_back(setup):
    settings, factory = setup
    selected = ExternalRecapture(source_dataset_id=300, source_job_id="original")
    rebuilt(settings, factory)
    fixture(settings, "late-child", b"child", 4, 301)
    (settings.data_root / "recapture/sources/late-child/manifest.json").unlink()
    item = stage(
        settings,
        "late-child",
        settings.jobs_dir / "late-child",
        dataset_id=301,
        platform_job_id="platform-late-child",
        sequence=4,
        selection=selected,
    )
    assert item["root_source_job_id"] == "original"
    save(
        settings.jobs_dir / "late-child/summary.json", {"recapture": {"source_job_id": "original"}}
    )
    published(factory, "late-child", 301)
    promote(settings, "late-child")
    assert latest(settings, 300)["source_job_id"] == "rebuilt"
    assert (
        read(settings.data_root / "recapture/roots/300.json")["latest_source_job_id"]
        == "late-child"
    )
    assert maintain(settings, factory)["deleted_originals"] == ["original"]
    assert latest(settings, 301)["source_job_id"] == "rebuilt"


def test_cleanup_interruption_retries_without_changing_new_baseline(setup, monkeypatch):
    from gsplat_service import recapture_retention

    settings, factory = setup
    rebuilt(settings, factory)
    rmtree = recapture_retention.shutil.rmtree
    with monkeypatch.context() as patch:

        def fail(_):
            raise PermissionError("fixture cleanup failure")

        patch.setattr(recapture_retention.shutil, "rmtree", fail)
        with pytest.raises(PermissionError):
            maintain(settings, factory)
    assert latest(settings, 300)["source_job_id"] == "rebuilt"
    payload = settings.data_root / "recapture/quarantine/original/payload"
    assert payload.exists()
    assert recapture_retention.shutil.rmtree is rmtree
    assert maintain(settings, factory)["purged"] == ["original"]
    assert not payload.exists()


def test_terminal_job_with_live_pid_defers_cleanup(setup):
    from gsplat_service.models import Job

    settings, factory = setup
    rebuilt(settings, factory)
    published(factory, "tearing-down", 301, status="cancelled", callback="failed")
    with factory() as db:
        db.get(Job, "tearing-down").process_pid = 12345
        db.commit()
    assert maintain(settings, factory)["deferred"] == "jobs_active"
    assert (settings.jobs_dir / "original").exists()


def test_duplicate_admission_survives_old_cache_deletion(tmp_path, sample_video):
    from test_external_protocol import TOKEN, external_request, make_service

    client, settings, queued = make_service(tmp_path)
    settings.recapture_enabled = True
    fixture(settings, "original")
    promote(settings, "original")
    body = external_request(sample_video)
    body["recapture"] = dict(source_dataset_id=300, source_job_id="original")
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with client:
        first = client.post("/v1/3dgs/jobs", json=body, headers=headers).json()
        assert first["accepted"]
        # Simulate a completed admission whose input source was replaced later.
        from gsplat_service.models import Job

        with client.app.state.session_factory() as db:
            db.get(Job, first["external_job_id"]).status = "failed"
            db.commit()
        fixture(settings, "new-original", sequence=10)
        promote(settings, "new-original")
        assert maintain(settings, client.app.state.session_factory)["deleted_originals"] == [
            "original"
        ]
        again = client.post("/v1/3dgs/jobs", json=body, headers=headers).json()
        assert again["accepted"] and again["external_job_id"] == first["external_job_id"]
        assert len(queued) == 1
        fresh = {**body, "job_id": "fresh-stale-source"}
        assert not client.post("/v1/3dgs/jobs", json=fresh, headers=headers).json()["accepted"]


def test_late_old_original_and_multiple_reruns_are_cleaned(setup):
    settings, factory = setup
    child(settings, factory, "latest-child", 301, 2)
    rebuilt(settings, factory, "newest", 30)
    rebuilt(settings, factory, "late-old", 20)
    assert latest(settings, 300)["source_job_id"] == "newest"
    result = maintain(settings, factory)
    assert set(result["deleted_originals"]) == {"original", "late-old"}
    assert source(settings, "latest-child")["status"] == "completed"
    rebuilt(settings, factory, "newest2", 40)
    assert maintain(settings, factory)["deleted_originals"] == ["newest"]
    assert latest(settings, 301)["source_job_id"] == "newest2"


def test_keep_external_file_dependencies_until_resolved(setup):
    settings, factory = setup
    child(settings, factory, "latest-child", 301, 2)
    project = settings.jobs_dir / "latest-child/ooosplat/native"
    (project / "external.ply").symlink_to(settings.jobs_dir / "original/ooosplat/native/final.ply")
    rebuilt(settings, factory)
    result = maintain(settings, factory)
    assert result["deleted_originals"] == []
    assert "original:external_links" in result["skipped"]
    assert (settings.jobs_dir / "original").is_dir()
    assert latest(settings, 300)["source_job_id"] == "rebuilt"


def test_admission_lock_makes_queued_pin_visible_before_cleanup(
    tmp_path, sample_video, monkeypatch
):
    from test_external_protocol import TOKEN, external_request, make_service

    from gsplat_service import external_protocol

    client, settings, queued = make_service(tmp_path)
    settings.recapture_enabled = True
    fixture(settings, "original")
    promote(settings, "original")
    entered, release, maintenance_started = threading.Event(), threading.Event(), threading.Event()
    original_validate = external_protocol.validate_external_request

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original_validate(*args, **kwargs)

    monkeypatch.setattr(external_protocol, "validate_external_request", paused)
    body = external_request(sample_video)
    body["recapture"] = dict(source_dataset_id=300, source_job_id="original")
    with client, ThreadPoolExecutor(max_workers=2) as pool:
        request = pool.submit(
            client.post, "/v1/3dgs/jobs", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert entered.wait(5)

        def cleanup():
            maintenance_started.set()
            return maintain(settings, client.app.state.session_factory)

        maintenance = pool.submit(cleanup)
        assert maintenance_started.wait(5)
        try:
            assert not maintenance.done()
        finally:
            release.set()
        assert request.result(timeout=10).json()["accepted"]
        assert maintenance.result(timeout=10)["deferred"] == "jobs_active"
    assert len(queued) == 1
