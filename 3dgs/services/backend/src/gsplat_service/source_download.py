"""Bounded, resumable downloads of immutable platform inputs.

Never rewrite signed URLs, follow redirects, or log credentials. Range responses
are validated before any bytes are appended; the complete file is atomically
published only after its declared length and MD5 both match.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import httpx

LOG = logging.getLogger(__name__)
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}
BLOCK = 64 * 1024


class SourceDownloadError(RuntimeError):
    """A safe message containing neither the signed URL nor request headers."""


@dataclass(frozen=True)
class DownloadPolicy:
    attempts: int = 6
    workers: int = 4
    range_bytes: int = 8 * 1024 * 1024
    deadline_seconds: float = 7200


DEFAULT_POLICY = DownloadPolicy()


def download_verified(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    destination: Path,
    *,
    size: int,
    md5: str,
    policy: DownloadPolicy = DEFAULT_POLICY,
    progress: Callable[[int, int], None] | None = None,
) -> str:
    if size <= 0 or not re.fullmatch(r"[a-fA-F0-9]{32}", md5):
        raise SourceDownloadError("invalid source length or MD5")
    if not (
        1 <= policy.attempts <= 12
        and 1 <= policy.workers <= 8
        and BLOCK <= policy.range_bytes <= 64 * 1024 * 1024
        and policy.deadline_seconds > 0
    ):
        raise SourceDownloadError("invalid source download policy")
    supplied = httpx.Headers(headers)
    if "range" in supplied or "if-range" in supplied:
        raise SourceDownloadError("source descriptor must identify the complete file")
    supplied.setdefault("Accept-Encoding", "identity")
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".download.part")
    # This job-owned scratch file is never exposed as a valid input. Downloads
    # of the same destination must be serialized by the existing job lease.
    with partial.open("wb") as stream:
        stream.truncate(size)
    stop = threading.Event()
    lock = threading.Lock()
    started = time.monotonic()
    received = 0
    etag: str | None = None

    def checkpoint() -> None:
        if stop.is_set():
            raise SourceDownloadError("source download stopped after another range failed")
        if time.monotonic() - started > policy.deadline_seconds:
            raise SourceDownloadError("source download exceeded its bounded time budget")

    def notify(delta: int) -> None:
        nonlocal received
        with lock:
            received += delta
            if progress:
                progress(received, size)

    def span(start: int, end: int, *, initial: bool = False, ranged: bool = True) -> int:
        nonlocal etag
        offset = start
        last_problem = "incomplete response"
        for attempt in range(policy.attempts):
            checkpoint()
            request_headers = httpx.Headers(supplied)
            if ranged or offset:
                request_headers["Range"] = f"bytes={offset}-{end}"
                if etag and not etag.startswith("W/"):
                    request_headers["If-Range"] = etag
            try:
                with client.stream("GET", url, headers=dict(request_headers)) as response:
                    status = response.status_code
                    if status not in {200, 206}:
                        if status not in RETRYABLE_STATUS:
                            raise SourceDownloadError(f"source returned HTTP {status}")
                        last_problem = f"HTTP {status}"
                    else:
                        if (
                            response.headers.get("Content-Encoding", "identity").lower()
                            != "identity"
                        ):
                            raise SourceDownloadError("source returned an encoded representation")
                        if status == 200:
                            if not initial:
                                # Never append a full 200 body at a nonzero offset.
                                raise SourceDownloadError("source ignored a required byte range")
                            # A server may ignore Range/If-Range. Restart the full
                            # representation safely, without mixing old bytes.
                            notify(-offset)
                            offset, end = 0, size - 1
                            ranged = False
                        else:
                            match = re.fullmatch(
                                r"bytes (\d+)-(\d+)/(\d+)",
                                response.headers.get("Content-Range", ""),
                            )
                            if not match or tuple(map(int, match.groups())) != (offset, end, size):
                                raise SourceDownloadError(
                                    "source returned an invalid Content-Range"
                                )
                        length = response.headers.get("Content-Length")
                        if length is not None and (
                            not length.isdigit() or int(length) != end - offset + 1
                        ):
                            raise SourceDownloadError(
                                "source response length does not match requested range"
                            )
                        current_etag = response.headers.get("ETag")
                        if etag and current_etag and current_etag != etag:
                            raise SourceDownloadError("source object changed during download")
                        if initial and etag is None:
                            etag = current_etag
                        with partial.open("r+b") as output:
                            output.seek(offset)
                            for chunk in response.iter_bytes(BLOCK):
                                checkpoint()
                                if offset + len(chunk) > end + 1:
                                    raise SourceDownloadError(
                                        "source response exceeds requested length"
                                    )
                                output.write(chunk)
                                offset += len(chunk)
                                notify(len(chunk))
                        if offset == end + 1:
                            return offset
                        last_problem = "source closed before the requested bytes were received"
            except httpx.TransportError as exc:
                # Exception messages can contain URLs. Persist only the class,
                # byte offset, and retry count; chain details stay in memory.
                last_problem = type(exc).__name__
                if offset == end + 1:
                    return offset  # All expected bytes arrived before a trailing close error.
            if attempt + 1 < policy.attempts:
                LOG.warning(
                    "Source download retry %s/%s at byte %s: %s",
                    attempt + 1,
                    policy.attempts,
                    offset,
                    last_problem,
                )
                time.sleep(min(2**attempt, 16))
        raise SourceDownloadError(
            f"source download failed after {policy.attempts} attempts "
            f"at byte {offset}: {last_problem}"
        )

    try:
        # Probe range support with useful data, not HEAD (many signed endpoints
        # permit GET only). Small/legacy inputs retain a normal full GET.
        large = size > 2 * policy.range_bytes
        first_end = min(BLOCK, size) - 1 if large else size - 1
        covered = span(0, first_end, initial=True, ranged=large)
        if covered < size:
            with ThreadPoolExecutor(max_workers=policy.workers) as pool:
                futures = [
                    pool.submit(span, offset, min(offset + policy.range_bytes, size) - 1)
                    for offset in range(covered, size, policy.range_bytes)
                ]
                try:
                    for future in as_completed(futures):
                        future.result()
                except BaseException:
                    stop.set()
                    for future in futures:
                        future.cancel()
                    raise
        digest = hashlib.md5(usedforsecurity=False)
        sha256 = hashlib.sha256()
        actual_size = 0
        with partial.open("rb") as stream:
            for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
                actual_size += len(chunk)
                digest.update(chunk)
                sha256.update(chunk)
        if received != size or actual_size != size or digest.hexdigest() != md5.lower():
            raise SourceDownloadError(
                "source file size or MD5 does not match the platform descriptor"
            )
        partial.replace(destination)
        return sha256.hexdigest()
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
