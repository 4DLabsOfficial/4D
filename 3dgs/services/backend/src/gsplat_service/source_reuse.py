"""Reuse verified original bytes, never a reconstruction or a signed URL.

The index owns no payload: it references ordinary job-owned source files, so
deleting a job still deletes its data. Every hit is copied and rehashed. Scope
includes the platform dataset, object key and origin, not temporary credentials.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit


def identity(request) -> dict:
    source = request.input.files[0]
    origin = urlsplit(source.url)
    return {"version": 1, "dataset": getattr(request, "dataset_key", str(request.dataset_id)),
            "origin": f"{origin.scheme}://{origin.netloc}{origin.path}",
            "object_key": source.object_key, "format": request.source_format,
            "size": source.file_size, "md5": source.content_md5.lower()}


class SourceReuse:
    def __init__(self, root: Path, jobs: Path):
        self.root, self.jobs = root, jobs.resolve()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)

    @contextmanager
    def locked(self, scope: dict, checkpoint=lambda: None, *,
               timing_database=None, job_id="private"):
        from .runtime_resources import interruptible_wait, wait_record

        key = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        path = self.root / (key + ".json")
        descriptor = os.open(self.root / (key + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        token, waiting = uuid.uuid4().hex, False
        try:
            with interruptible_wait():
                while True:
                    checkpoint()
                    try:
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if not waiting:
                            wait_record(timing_database, job_id, token, "source_reuse")
                            waiting = True
                        time.sleep(0.1)
                if waiting:
                    wait_record(timing_database, job_id, token, "source_reuse", finish=True)
                    waiting = False
            yield path
        finally:
            try:
                if waiting:
                    wait_record(timing_database, job_id, token, "source_reuse", finish=True)
            finally:
                os.close(descriptor)

    def valid_path(self, value: str) -> Path:
        path = self.jobs / value
        resolved = path.resolve(strict=True)
        if (not resolved.is_relative_to(self.jobs) or resolved != path.absolute()
                or len(Path(value).parts) != 3
                or Path(value).parts[1] != "source"
                or path.name not in {"input.mp4", "input.zip"}
                or not stat.S_ISREG(path.stat().st_mode)):
            raise ValueError("invalid job-owned source reference")
        return path

    def copy_verified(self, source: Path, destination: Path, scope: dict,
                      expected_sha: str | None, checkpoint) -> str | None:
        temporary = destination.with_name(destination.name + ".reuse.part")
        try:
            source = self.valid_path(str(source.relative_to(self.jobs)))
            if source.stat().st_size != scope["size"]:
                return None
            if destination.exists() or temporary.exists() or source == destination:
                raise FileExistsError("source reuse requires a new destination")
            md5, sha, size = hashlib.md5(usedforsecurity=False), hashlib.sha256(), 0
            with source.open("rb") as incoming, temporary.open("xb") as outgoing:
                for chunk in iter(lambda: incoming.read(8 * 1024 * 1024), b""):
                    checkpoint()
                    outgoing.write(chunk)
                    size += len(chunk)
                    md5.update(chunk)
                    sha.update(chunk)
            if (size != scope["size"] or md5.hexdigest() != scope["md5"]
                    or (expected_sha is not None and sha.hexdigest() != expected_sha)):
                return None
            checkpoint()
            temporary.replace(destination)
            return sha.hexdigest()
        except (OSError, ValueError):
            return None  # Missing/deleted/corrupt index entries are cache misses.
        finally:
            temporary.unlink(missing_ok=True)

    def get_or_download(self, scope, destination, download, *, candidates=(),
                        checkpoint=lambda: None, on_hit=lambda: None,
                        timing_database=None, job_id="private"):
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self.locked(scope, checkpoint, timing_database=timing_database, job_id=job_id) as index:
            references = []
            try:
                record = json.loads(index.read_text())
                if record["identity"] == scope:
                    references.append((self.valid_path(record["path"]), record["sha256"]))
            except (OSError, ValueError, KeyError, TypeError):
                pass
            references += [(Path(p), None) for p in candidates]
            sha = None
            for path, expected in references:
                sha = self.copy_verified(path, destination, scope, expected, checkpoint)
                if sha:
                    on_hit()
                    break
            if sha is None:
                checkpoint()
                sha = download()
            # Register only verified complete input. No copied weights, poses,
            # maps or results enter this index; no extra original-video copy.
            record = {"identity": scope, "path": str(destination.relative_to(self.jobs)),
                      "sha256": sha}
            pending = index.with_name(index.name + f".{os.getpid()}.tmp")
            try:
                with pending.open("x") as output:
                    json.dump(record, output, sort_keys=True)
                os.chmod(pending, 0o600)
                pending.replace(index)
            finally:
                pending.unlink(missing_ok=True)
            return sha
