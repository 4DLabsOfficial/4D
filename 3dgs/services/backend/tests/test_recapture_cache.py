import sqlite3
from pathlib import Path

import pytest

from gsplat_service.config import Settings
from gsplat_service.recapture_cache import (
    latest,
    promote,
    public,
    seal_database,
    source,
    stage,
    validate_selection,
)
from gsplat_service.recapture_runtime import save
from gsplat_service.schemas import ExternalRecapture


def fixture(settings, identity, marker=b"ply\n", sequence=1, dataset=300):
    job = settings.jobs_dir / identity
    project = job / "ooosplat/native"
    (project / "work/colmap").mkdir(parents=True)
    (project / "work/frames").mkdir()
    (project / "work/colmap_frames").mkdir()
    save(project / "project.json", {"id": "test"})
    save(project / "state.json", {"stage": "completed"})
    (project / "final.ply").write_bytes(marker)
    with sqlite3.connect(project / "work/colmap/database.db") as db:
        db.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT)")
        db.execute("INSERT INTO images VALUES (1, 'frame.jpg')")
    save(job / "ooosplat-result.json", {"projectPath": str(project)})
    return stage(
        settings,
        identity,
        job,
        dataset_id=dataset,
        platform_job_id="platform-" + identity,
        sequence=sequence,
    )


def test_training_map_cannot_be_imported_as_a_sift_cache(tmp_path):
    settings = Settings(data_root=tmp_path, recapture_enabled=True)
    job = settings.jobs_dir / "training-only"
    job.mkdir(parents=True)
    save(job / "summary.json", {"ordinary_sfm_receipt": {"training_feature_family": "superpoint"}})
    with pytest.raises(ValueError, match="without an activated recapture cache"):
        fixture(settings, job.name)
    assert not (job / "cache-database-backups").exists()


def test_not_available_until_successfully_published(tmp_path):
    settings = Settings(data_root=tmp_path, recapture_enabled=True)
    built = fixture(settings, "first")
    assert built["status"] == "built"
    with pytest.raises(ValueError):
        source(settings, "first")
    promote(settings, "first")
    ready = latest(settings, 300)
    assert ready["source_job_id"] == "first"
    assert Path(ready["project"]).is_dir()
    assert "project" not in public(ready) and "job_directory" not in public(ready)


def test_late_old_run_and_failed_replacement_do_not_win(tmp_path):
    settings = Settings(data_root=tmp_path, recapture_enabled=True)
    fixture(settings, "new", b"new", 20)
    promote(settings, "new")
    fixture(settings, "old", b"old", 10)
    promote(settings, "old")
    fixture(settings, "failed-publication", b"unpublished", 30)
    assert latest(settings, 300)["source_job_id"] == "new"


def test_explicit_dataset_and_revision_integrity(tmp_path):
    settings = Settings(data_root=tmp_path, recapture_enabled=True)
    fixture(settings, "first")
    promote(settings, "first")
    selection = ExternalRecapture(source_job_id="first", source_dataset_id=300)
    assert validate_selection(settings, selection)["dataset_id"] == 300
    with pytest.raises(ValueError):
        source(settings, "first", dataset_id=301)
    (Path(source(settings, "first")["project"]) / "final.ply").write_bytes(b"changed")
    with pytest.raises(ValueError):
        validate_selection(settings, selection)


@pytest.mark.parametrize("identity", ["../first", "/first", "a/b", "", "a" * 129])
def test_no_arbitrary_filesystem_paths(tmp_path, identity):
    with pytest.raises(ValueError):
        source(Settings(data_root=tmp_path), identity)


def test_cache_removed_or_ply_only_cannot_be_claimed_as_recapture_ready(tmp_path):
    settings = Settings(data_root=tmp_path, recapture_enabled=True)
    fixture(settings, "first")
    promote(settings, "first")
    path = Path(source(settings, "first")["project"]) / "work/colmap/database.db"
    path.unlink()
    with pytest.raises(ValueError):
        latest(settings, 300)


def test_native_project_cannot_point_to_another_task(tmp_path):
    settings = Settings(data_root=tmp_path, recapture_enabled=True)
    fixture(settings, "first")
    other = settings.jobs_dir / "other"
    other.mkdir()
    save(
        other / "ooosplat-result.json",
        {"projectPath": str(settings.jobs_dir / "first/ooosplat/native")},
    )
    with pytest.raises(ValueError):
        stage(settings, "other", other, dataset_id=300, platform_job_id="p", sequence=2)


def test_native_recapture_cannot_be_silently_imported_as_original(tmp_path):
    settings = Settings(data_root=tmp_path, recapture_enabled=True)
    built = fixture(settings, "original")
    project = Path(built["project"])
    save(
        project / "project.json",
        {"id": "test", "reshoot": {"sourceImageCount": 1200, "reshootFrameCount": 600}},
    )
    with pytest.raises(ValueError, match="registered as an original"):
        stage(
            settings,
            "original",
            settings.jobs_dir / "original",
            dataset_id=300,
            platform_job_id="p",
            sequence=2,
        )
    # Existing bindings need an explicit source/model provenance migration,
    # not a performance release that suddenly disables a published dataset.


def test_source_selection_is_strict_and_opt_in(tmp_path):
    with pytest.raises(ValueError):
        ExternalRecapture(source_job_id="../first", source_dataset_id=300)
    with pytest.raises(ValueError):
        ExternalRecapture(source_job_id="first", source_dataset_id=300, unexpected=True)
    with pytest.raises(ValueError):
        validate_selection(
            Settings(data_root=tmp_path),
            ExternalRecapture(source_job_id="first", source_dataset_id=300),
        )


def test_seal_includes_committed_wal_and_preserves_original_bytes(tmp_path):
    project = tmp_path / "native"
    (project / "work/colmap").mkdir(parents=True)
    save(project / "state.json", {"stage": "completed"})
    path = project / "work/colmap/database.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE images (id INTEGER, name TEXT)")
    db.execute("INSERT INTO images VALUES (123, 'committed-in-wal.jpg')")
    db.commit()
    original = {p.name: p.read_bytes() for p in path.parent.iterdir()}
    db.close()
    # Recreate a closed WAL snapshot with committed data not yet checkpointed.
    for name, content in original.items():
        (path.parent / name).write_bytes(content)
    result = seal_database(project, tmp_path / "backups")
    backup = Path(result["original_backup"])
    for name, content in original.items():
        assert (backup / name).read_bytes() == content
    before = {p.name: p.read_bytes() for p in path.parent.iterdir()}
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    assert db.execute("SELECT * FROM images").fetchall() == [(123, "committed-in-wal.jpg")]
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    db.close()
    assert {p.name: p.read_bytes() for p in path.parent.iterdir()} == before
    assert seal_database(project, tmp_path / "backups")["sha256"] == result["sha256"]
    assert len(list((tmp_path / "backups").iterdir())) == 1


def test_never_seal_running_project(tmp_path):
    save(tmp_path / "state.json", {"stage": "training"})
    with pytest.raises(ValueError, match="running"):
        seal_database(tmp_path, tmp_path / "backups")
