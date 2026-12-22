"""Reclaim only explicitly marked, delivered external jobs. Never scan old workspaces."""

import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .models import Job

LOG = logging.getLogger(__name__)


def delivered(path, platform, native):
    if not path:
        return False
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as db:
        row = db.execute(
            "SELECT result FROM jobs WHERE id=? AND external_id=? AND sent=1 "
            "AND NOT EXISTS (SELECT 1 FROM cancellations WHERE id=?)",
            (platform, native, platform),
        ).fetchone()
    if not row or not row[0]:
        return False
    result = json.loads(row[0])
    return (
        result.get("job_id") == platform
        and result.get("external_job_id") == native
        and result.get("status") == "success"
    )


def _collect(settings, factory, marker):
    from .external_protocol import ExternalJobIO

    native = marker.name
    if (
        settings.recapture_enabled
        or not re.fullmatch("[a-f0-9]{32}", native)
        or marker.is_symlink()
    ):
        return
    transport = marker.read_text(encoding="ascii")
    if transport not in {"http", "rocketmq"}:
        return
    with factory() as session:
        job = session.get(Job, native)
        if not job or job.status != "completed" or job.process_pid or job.cancel_requested:
            return
        link = job.external_job
        if not link or link.status != "completed" or link.callback_status != "success":
            return
        if transport == "rocketmq" and not delivered(
            os.environ.get("SPLAT_PHASE_OUTBOX"), link.platform_job_id, native
        ):
            return
    directory = settings.jobs_dir / native
    if directory.is_symlink() or directory.resolve().parent != settings.jobs_dir.resolve():
        return
    ExternalJobIO.purge_workspace(directory)
    marker.unlink(missing_ok=True)
    LOG.info("Reclaimed delivered workspace %s via %s", native, transport)


def schedule(settings, factory, native, transport):
    # Called only after a successful publication transaction. A disk error must
    # never turn that success into a second, contradictory failure callback.
    if settings.recapture_enabled or not re.fullmatch("[a-f0-9]{32}", native):
        return
    try:
        root = settings.data_root / "delivery-cleanup"
        root.mkdir(mode=0o700, exist_ok=True)
        if root.is_symlink():
            return
        marker = root / native
        with marker.open("x", encoding="ascii") as stream:
            stream.write(transport)
        _collect(settings, factory, marker)
    except Exception:
        LOG.exception("Workspace retention required for %s", native)


def sweep(settings, factory):
    root = settings.data_root / "delivery-cleanup"
    if settings.recapture_enabled or not root.is_dir() or root.is_symlink():
        return
    for marker in list(root.iterdir()):
        try:
            _collect(settings, factory, marker)
        except FileNotFoundError:
            continue
        except Exception:
            LOG.exception("Deferred cleanup for %s", marker.name)
