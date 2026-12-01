"""Small, private failure evidence that survives external-job data cleanup."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

DIRECTORY = "failure-diagnostics"
MAX_LOG_BYTES = 2 * 1024 * 1024


def redact(value: str) -> str:
    value = re.sub(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", "", value)
    value = re.sub(r"https?://[^\s\"'<>]+", "[URL REDACTED]", value)
    value = re.sub(r"Bearer\s+[^\s\"'<>]+", "Bearer [REDACTED]", value, flags=re.I)
    value = re.sub(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", "[JWT REDACTED]", value)
    return re.sub(
        r"((?:[\"']?)(?:password|access[_-]?token|refresh[_-]?token|api[_-]?key|"
        r"authorization|x-amz-signature)(?:[\"']?)\s*[:=]\s*)"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)",
        r"\1[REDACTED]", value, flags=re.I,
    )


def log_tail(path: Path, limit: int = MAX_LOG_BYTES) -> str:
    """Read bounded complete lines; do not follow a substituted log symlink."""
    if path.is_symlink() or path.parent.is_symlink():
        return ""
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            offset = max(0, size - limit)
            stream.seek(offset)
            payload = stream.read(limit)
        if offset:
            payload = payload.partition(b"\n")[2]
        return redact(payload.decode("utf-8", errors="replace")).strip()
    except FileNotFoundError:
        return ""


def preserve(job_dir: Path, job_id: str, stage: str, error: Exception) -> Path:
    """Save only a bounded log tail and metadata, never input/credentials/env."""
    directory = job_dir / DIRECTORY
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.resolve().parent != job_dir.resolve():
        raise OSError("unsafe failure diagnostics directory")
    directory.chmod(0o700)
    source = job_dir / "logs" / "worker-pipeline.log"
    contents = log_tail(source)
    metadata = {
        "schema": 1,
        "job_id": job_id,
        "stage": stage,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "error_type": type(error).__name__,
        "error": redact(str(error))[-8000:],
        "log": "worker-pipeline.log" if contents else None,
        "log_limit_bytes": MAX_LOG_BYTES,
        "credentials_redacted": True,
        "archive_includes_source_or_results": False,
    }
    for name, value in (
        ("worker-pipeline.log", contents + "\n"),
        ("failure.json", json.dumps(metadata, ensure_ascii=False, indent=2) + "\n"),
    ):
        descriptor = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
    return directory
