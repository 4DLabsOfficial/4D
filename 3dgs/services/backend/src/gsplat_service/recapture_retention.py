"""Keep current original + latest recapture across successful original reruns.

Replaced original caches are freed after publication and an idle check.
Obsolete recaptures retain their existing 24h recovery period. Never delete
cloud objects, platform records, in-flight work, or unregistered data.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from sqlalchemy import or_, select

from .models import ExternalJob, Job
from .recapture_cache import POLICY, advance_binding, identifier, lineage, lock, root
from .recapture_runtime import read, save

GRACE_SECONDS = 24 * 60 * 60


def _audit(settings, identity, directory):
    destination = root(settings) / "sources" / identity / "audit"
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("summary.json", "ooosplat-result.json"):
        path = directory / name
        if path.is_file() and not path.is_symlink():
            shutil.copy2(path, destination / name)
    logs = directory / "logs"
    if not logs.resolve().is_relative_to(directory.resolve()):
        return
    for logfile in sorted(logs.glob("*.log"))[:24]:
        if logfile.is_symlink() or not logfile.is_file():
            continue
        with logfile.open("rb") as stream:
            stream.seek(max(0, logfile.stat().st_size - 512 * 1024))
            (destination / logfile.name).write_bytes(stream.read(512 * 1024))


def _has_external_links(directory, manifests, protected):
    # Hard links survive unlink; external symbolic links do not.
    for identity in protected:
        item = manifests.get(identity)
        if item is None:
            continue
        project = Path(item["project"])
        if not project.is_dir():
            raise ValueError("protected project is missing; refuse cleanup")
        if project.resolve().is_relative_to(directory):
            return True
        for parent, directories, files in os.walk(project, followlinks=False):
            for name in [*directories, *files]:
                path = Path(parent) / name
                if path.is_symlink() and path.resolve().is_relative_to(directory):
                    return True
    return False


def maintain(settings, factory, *, dry_run=False, now=None):
    if not settings.recapture_enabled:
        return {"enabled": False}
    clock = time.time() if now is None else now
    report = dict(
        policy=POLICY,
        dry_run=dry_run,
        quarantined=[],
        purged=[],
        deleted_originals=[],
        protected=[],
        skipped=[],
    )
    with lock(settings):
        with factory() as session:
            # Admission holds this registry lock through its DB commit, so no
            # validated-but-uncommitted request can race this idle check.
            active = session.scalars(
                select(Job.id).where(
                    or_(
                        Job.status.not_in(("completed", "failed", "cancelled")),
                        Job.process_pid.is_not(None),
                    )
                )
            ).all()
            rows = session.execute(
                select(Job.id, Job.status, ExternalJob.callback_status).outerjoin(
                    ExternalJob, Job.id == ExternalJob.internal_job_id
                )
            ).all()
        if active:
            return {**report, "deferred": "jobs_active"}
        states = {identity: (status, callback) for identity, status, callback in rows}
        manifests, bindings = {}, {}
        for path in sorted((root(settings) / "sources").glob("*/manifest.json")):
            item = read(path)
            if item.get("status") != "completed":
                continue
            try:
                if identifier(item["source_job_id"]) != path.parent.name:
                    raise ValueError("source registry identity mismatch")
                original, dataset = lineage(settings, item)
                item.update(
                    root_source_job_id=original,
                    root_dataset_id=dataset,
                    is_recapture=original != item["source_job_id"],
                    retention_policy=POLICY,
                )
                manifests[item["source_job_id"]] = item
                if dataset is not None and dataset not in bindings:
                    index = root(settings) / "roots" / f"{dataset}.json"
                    bindings[dataset] = read(index) if index.exists() else None
            except (OSError, ValueError, KeyError):
                report["skipped"].append(path.parent.name)
        # Group by dataset identity, NOT by original revision. Otherwise every
        # rerun incorrectly protects its own obsolete original forever.
        for item in sorted(manifests.values(), key=lambda m: (m["is_recapture"], m["sequence"])):
            dataset = item["root_dataset_id"]
            if dataset is not None:
                bindings[dataset] = advance_binding(settings, item, bindings.get(dataset))
            if not dry_run:
                save(root(settings) / "sources" / item["source_job_id"] / "manifest.json", item)
        protected = {m["source_job_id"] for m in manifests.values() if m["root_dataset_id"] is None}
        for dataset, binding in bindings.items():
            group = {
                m["source_job_id"] for m in manifests.values() if m["root_dataset_id"] == dataset
            }
            original, latest = (
                binding["original_source_job_id"],
                binding.get("latest_source_job_id"),
            )
            if original not in group or (latest and latest not in group):
                protected.update(group)
                report["skipped"].append(f"invalid-root-{dataset}")
                continue
            protected.add(original)
            if latest:
                protected.add(latest)
            if not dry_run:
                save(root(settings) / "roots" / f"{dataset}.json", binding)
        # Keep chained *recapture* parents for compatibility. A completed
        # child's original-reference is provenance, not a permanent source pin.
        pending = list(protected)
        while pending:
            item = manifests.get(pending.pop())
            if item is None:
                continue
            summary = Path(item["job_directory"]) / "summary.json"
            parent = (
                read(summary).get("recapture", {}).get("source_job_id")
                if summary.is_file()
                else None
            )
            if (
                parent in manifests
                and manifests[parent]["is_recapture"]
                and parent not in protected
            ):
                protected.add(parent)
                pending.append(parent)
        report["protected"] = sorted(protected)
        trash = root(settings) / "quarantine"
        for identity, item in manifests.items():
            if identity in protected:
                continue
            dataset = item["root_dataset_id"]
            binding = bindings.get(dataset)
            replaced = (
                not item["is_recapture"]
                and binding is not None
                and (identity in binding.get("superseded_originals", []))
            )
            state = states.get(identity)
            # Operator-imported originals have no SQL Job. Only a recorded
            # supersession by a published original permits their deletion.
            if not (replaced and state is None) and state != ("completed", "success"):
                report["skipped"].append(identity)
                continue
            if not item["is_recapture"] and not replaced:
                continue
            directory = settings.jobs_dir / identifier(identity)
            if (
                directory.is_symlink()
                or directory.resolve() != Path(item["job_directory"]).resolve()
                or not directory.is_dir()
            ):
                report["skipped"].append(identity)
                continue
            if _has_external_links(directory.resolve(), manifests, protected):
                report["skipped"].append(identity + ":external_links")
                continue
            report["quarantined"].append(identity)
            if replaced:
                report["deleted_originals"].append(identity)
            if dry_run:
                continue
            destination = trash / identity
            destination.mkdir(parents=True, exist_ok=True, mode=0o700)
            _audit(settings, identity, directory)
            save(
                destination / "retirement.json",
                dict(
                    job_id=identity,
                    original_path=str(directory),
                    retired_at=clock,
                    purge_after=clock if replaced else clock + GRACE_SECONDS,
                    root_dataset_id=dataset,
                    root_source_job_id=item["root_source_job_id"],
                    cache_kind="superseded_original" if replaced else "recapture",
                    policy=POLICY,
                ),
            )
            os.rename(directory, destination / "payload")
            item.update(status="retired", retired_at=clock)
            save(root(settings) / "sources" / identity / "manifest.json", item)
        for path in trash.glob("*/retirement.json"):
            receipt = read(path)
            identity = identifier(receipt["job_id"])
            if (
                path.parent.name != identity
                or path.parent.is_symlink()
                or receipt.get("policy") != POLICY
            ):
                continue
            binding = bindings.get(receipt.get("root_dataset_id"))
            safe_original = (
                receipt.get("cache_kind") == "superseded_original"
                and binding is not None
                and identity in binding.get("superseded_originals", [])
            )
            if identity in protected or clock < receipt["purge_after"]:
                continue
            if not safe_original and states.get(identity) != ("completed", "success"):
                continue
            payload = path.parent / "payload"
            if (
                payload.is_symlink()
                or not payload.is_dir()
                or Path(receipt["original_path"]) != settings.jobs_dir / identity
            ):
                continue
            report["purged"].append(identity)
            if not dry_run:
                shutil.rmtree(payload)
                save(path, {**receipt, "purged_at": clock})
        if not dry_run:
            save(root(settings) / "retention-last.json", {**report, "checked_at": clock})
    return report
