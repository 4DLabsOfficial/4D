"""Durable references to complete native projects, never to a PLY-only result."""

from __future__ import annotations

import fcntl
import os
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .media import sha256_file
from .recapture_runtime import IDENTIFIER, read, save

POLICY = "original-plus-latest-v1"


def lineage(settings, manifest, seen=()):
    """Resolve old caches from recorded provenance, never from names or newest IDs."""
    identity = identifier(manifest["source_job_id"])
    if identity in seen or len(seen) >= 32:
        raise ValueError("invalid recapture ancestry")
    if manifest.get("root_source_job_id"):
        return manifest["root_source_job_id"], manifest["root_dataset_id"]
    directory = Path(manifest["job_directory"])
    if directory.resolve() != (settings.jobs_dir / identity).resolve():
        raise ValueError("invalid retained job directory")
    summary = directory / "summary.json"
    parent = read(summary).get("recapture", {}).get("source_job_id") if summary.is_file() else None
    if not parent:
        return identity, manifest["dataset_id"]
    original = read(root(settings) / "sources" / identifier(parent) / "manifest.json")
    return lineage(settings, original, (*seen, identity))


def root(settings):
    return settings.data_root / "recapture"


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("invalid retained source job ID")
    return value


def seal_database(project, backup_root):
    """Publish a closed, self-contained SQLite snapshot before making a source immutable.

    Even SQLITE_OPEN_READONLY may create WAL/SHM files (sqlite.org/wal.html).
    SQLite's backup API includes committed WAL transactions; copying only .db
    or ignoring auxiliary-file changes in the source inventory would not be safe.
    Original bytes are retained outside the native project for recovery.
    Caller holds the registry lock and must only supply a completed idle project.
    """
    project = Path(project).resolve(strict=True)
    if read(project / "state.json").get("stage") != "completed":
        raise ValueError("cannot seal a running native database")
    database = project / "work/colmap/database.db"
    with database.open("rb") as stream:
        header = stream.read(20)
    if not header.startswith(b"SQLite format 3\x00"):
        raise ValueError("retained feature database is not SQLite")
    auxiliaries = [Path(str(database) + suffix) for suffix in ("-wal", "-shm")]
    if header[18:20] == b"\x01\x01" and not any(p.exists() for p in auxiliaries):
        return {"journal_mode": "delete", "sha256": sha256_file(database)}
    backup_root = Path(backup_root)
    backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup = Path(tempfile.mkdtemp(prefix="sqlite-seal-", dir=backup_root))
    for path in [database, *auxiliaries]:
        if path.exists():
            shutil.copy2(path, backup / path.name)
    snapshot = backup / "snapshot.db"
    original = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=30)
    destination = sqlite3.connect(snapshot, timeout=30)
    try:
        original.backup(destination)
        mode = destination.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        if mode != "delete" or destination.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("could not seal the completed feature database")
    finally:
        destination.close()
        original.close()
    # Closing the read-only connection may itself remove/create sidecars. Only
    # the completed copy is touched; preserve any survivors before replacement.
    for path in auxiliaries:
        if path.exists():
            path.rename(backup / (path.name + ".after-close"))
    with snapshot.open("rb") as stream:
        os.fsync(stream.fileno())
    os.replace(snapshot, database)
    result = {
        "journal_mode": "delete",
        "sha256": sha256_file(database),
        "original_backup": str(backup),
    }
    save(backup / "sealed.json", result)
    return result


def source(settings, job_id, *, dataset_id=None):
    identity = identifier(job_id)
    manifest = read(root(settings) / "sources" / identity / "manifest.json")
    if manifest.get('status')=='cleared':
        raise ValueError('The old reconstruction cache is no longer available. Reprocess the source data before recapturing.')
    if manifest.get("status") != "completed":
        raise ValueError("source reconstruction has not completed")
    if dataset_id is not None and manifest.get("dataset_id") != dataset_id:
        raise ValueError("source dataset does not match the retained project")
    project = Path(manifest["project"]).resolve(strict=True)
    allowed = (settings.jobs_dir.resolve(), (root(settings) / "imports").resolve())
    if not any(project.is_relative_to(parent) and project != parent for parent in allowed):
        raise ValueError("retained project is outside the dedicated cache scope")
    required = ("project.json", "state.json", "final.ply", "work/colmap/database.db")
    if any(not (project / name).is_file() for name in required):
        raise ValueError("source has no complete reconstruction cache")
    if not (project / "work/frames").is_dir() or not (project / "work/colmap_frames").is_dir():
        raise ValueError("source has no original images and feature-image cache")
    if sha256_file(project / "final.ply") != manifest["model_sha256"]:
        raise ValueError("source model differs from its retained revision")
    original, dataset = lineage(settings, manifest)
    return {
        **manifest,
        "root_source_job_id": original,
        "root_dataset_id": dataset,
        "is_recapture": original != identity,
        "retention_policy": POLICY,
    }


@contextmanager
def lock(settings, exclusive=True):
    directory = root(settings)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "registry.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield


def stage(settings, job_id, job_dir, *, dataset_id, platform_job_id, sequence, selection=None):
    """Do not move the native project: existing absolute paths remain valid."""
    identity = identifier(job_id)
    job_dir = Path(job_dir).resolve(strict=True)
    if not job_dir.is_relative_to(settings.jobs_dir.resolve()):
        raise ValueError("job cache is outside jobs storage")
    result = read(job_dir / "ooosplat-result.json")
    project = Path(result["projectPath"]).resolve(strict=True)
    if not project.is_relative_to(job_dir):
        raise ValueError("native result refers to another job")
    if read(project / "state.json").get("stage") != "completed":
        raise ValueError("only a completed native reconstruction can be retained")
    if selection is None and read(project / "project.json").get("reshoot") is not None:
        raise ValueError("a native recapture project cannot be registered as an original baseline")
    manifest = dict(
        version=1,
        source_job_id=identity,
        dataset_id=dataset_id,
        platform_job_id=platform_job_id,
        project=str(project),
        job_directory=str(job_dir),
        model_sha256=sha256_file(project / "final.ply"),
        status="built",
        sequence=sequence,
        storage="a100-data1",
        immutable_original=True,
    )
    summary_path=job_dir/'summary.json'
    if summary_path.is_file():
        summary=read(summary_path)
        receipt = summary.get("ordinary_sfm_receipt") or {}
        if (receipt.get("training_feature_family") == "superpoint"
                and not summary.get("recapture_cache_compatibility")):
            raise ValueError("Cannot retain a training map without an activated recapture cache")
        manifest['algorithm_profile']=summary.get('algorithm')
        manifest['cache_feature_family']=summary.get('recapture_feature_family', 'sift')
    # This is an already-admitted job. A concurrent original rerun may have
    # advanced the public baseline; its immutable admission source remains valid.
    original = (
        validate_selection(settings, selection, require_current=False)
        if selection is not None
        else None
    )
    manifest.update(
        version=2,
        retention_policy=POLICY,
        is_recapture=original is not None,
        root_source_job_id=original["source_job_id"] if original else identity,
        root_dataset_id=original["dataset_id"] if original else dataset_id,
    )
    destination = root(settings) / "sources" / identity / "manifest.json"
    with lock(settings):
        manifest["database_snapshot"] = seal_database(project, job_dir / "cache-database-backups")
        if destination.exists():
            existing = read(destination)
            if existing["model_sha256"] != manifest["model_sha256"]:
                raise ValueError("a retained source revision cannot be overwritten")
            return existing
        save(destination, manifest)
    return manifest


def promote(settings, job_id):
    """Publish only after successful artifact publication; older runs cannot win."""
    path = root(settings) / "sources" / identifier(job_id) / "manifest.json"
    with lock(settings):
        manifest = read(path)
        manifest["status"] = "completed"
        save(path, manifest)
        manifest = source(settings, job_id)
        if manifest["dataset_id"] is not None:
            latest = root(settings) / "datasets" / f"{manifest['dataset_id']}.json"
            current = read(latest) if latest.exists() else None
            if current is None or current["sequence"] <= manifest["sequence"]:
                save(latest, {k: manifest[k] for k in ("source_job_id", "dataset_id", "sequence")})
        _index_root(settings, manifest)
    return public(manifest)


def latest(settings, dataset_id):
    if type(dataset_id) is not int or dataset_id <= 0:
        raise ValueError("invalid source dataset ID")
    binding = root(settings) / "roots" / f"{dataset_id}.json"
    if binding.is_file():
        return source(settings, read(binding)["original_source_job_id"], dataset_id=dataset_id)
    row = read(root(settings) / "datasets" / f"{dataset_id}.json")
    manifest = source(settings, row["source_job_id"], dataset_id=dataset_id)
    # Querying a child returns the original baseline, not a chainable child.
    binding = root(settings) / "roots" / f"{manifest['root_dataset_id']}.json"
    if binding.is_file():
        return source(
            settings,
            read(binding)["original_source_job_id"],
            dataset_id=manifest["root_dataset_id"],
        )
    return source(settings, manifest["root_source_job_id"], dataset_id=manifest["root_dataset_id"])


def advance_binding(settings, manifest, current):
    """Pure index transition shared by promotion and dry-run cache maintenance."""
    dataset = manifest["root_dataset_id"]
    if dataset is None:
        return None
    original = manifest["root_source_job_id"]
    current = (
        dict(current)
        if current
        else dict(
            root_dataset_id=dataset,
            original_source_job_id=original,
            latest_source_job_id=None,
            latest_sequence=-1,
            retention_policy=POLICY,
        )
    )
    if "original_sequence" not in current:
        previous = read(
            root(settings) / "sources" / current["original_source_job_id"] / "manifest.json"
        )
        current["original_sequence"] = previous["sequence"]
    current["baseline_policy"] = "latest-successful-original-v1"
    if not manifest["is_recapture"]:
        superseded = set(current.get("superseded_originals", []))
        old_order = (current["original_sequence"], current["original_source_job_id"])
        new_order = (manifest["sequence"], manifest["source_job_id"])
        if new_order >= old_order:
            if current["original_source_job_id"] != original:
                superseded.add(current["original_source_job_id"])
            current.update(original_source_job_id=original, original_sequence=manifest["sequence"])
        elif original != current["original_source_job_id"]:
            superseded.add(original)
        superseded.discard(current["original_source_job_id"])
        current["superseded_originals"] = sorted(superseded)
    # A previously admitted recapture may finish after the original was rerun.
    # Keep that independent latest result; never roll the original back to it.
    if manifest["is_recapture"] and manifest["sequence"] >= current["latest_sequence"]:
        current.update(
            latest_source_job_id=manifest["source_job_id"],
            latest_dataset_id=manifest["dataset_id"],
            latest_sequence=manifest["sequence"],
        )
    return current


def _index_root(settings, manifest):
    dataset = manifest["root_dataset_id"]
    if dataset is None:
        return
    path = root(settings) / "roots" / f"{dataset}.json"
    current = read(path) if path.exists() else None
    save(path, advance_binding(settings, manifest, current))


def original_for_selection(settings, selection, *, require_current=True):
    retained = source(settings, selection.source_job_id, dataset_id=selection.source_dataset_id)
    if retained["is_recapture"]:
        raise ValueError(
            "recapture must start from the original reconstruction, not a recapture result"
        )
    path = root(settings) / "roots" / f"{retained['dataset_id']}.json"
    if (
        require_current
        and path.exists()
        and read(path)["original_source_job_id"] != retained["source_job_id"]
    ):
        raise ValueError("recapture must use the pinned original revision")
    return retained


def public(manifest):
    return {
        k: manifest[k]
        for k in (
            "source_job_id",
            "dataset_id",
            "platform_job_id",
            "model_sha256",
            "status",
            "storage",
            "root_dataset_id",
            "root_source_job_id",
            "retention_policy",
        )
        if k in manifest
    }


def validate_selection(settings, selection, *, require_current=True):
    if not settings.recapture_enabled:
        raise ValueError("recapture is not enabled")
    return original_for_selection(settings, selection, require_current=require_current)
