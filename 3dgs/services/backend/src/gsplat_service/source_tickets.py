"""Resolve and renew per-job 4DLabs source tickets without forwarding the credential."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import stat
import time
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .schemas import ExternalSourceFile
from .source_download import RETRYABLE_STATUS, SourceDownloadError

TICKET_ROOT = "https://pipeaas.tokenfair.cn/4d/internal/3dgs/jobs"
CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
FORBIDDEN_HEADERS = {
    "host",
    "range",
    "if-range",
    "connection",
    "proxy-authorization",
    "transfer-encoding",
    "content-length",
    "cookie",
}
_private_http = ContextVar("source_ticket_private_http", default=False)


class _HideSignedRequests(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _private_http.get()


# HTTPX logs entire URLs at INFO, including OSS signatures. Leave unrelated
# requests alone and suppress only the ticket and source requests below.
logging.getLogger("httpx").addFilter(_HideSignedRequests())


class SourceTicketError(SourceDownloadError):
    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class _TemporaryDownloadError(Exception):
    pass


class _Ticket(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    url: str = Field(repr=False)
    method: str
    headers: dict[str, str] = Field(repr=False)
    expires_at: datetime
    file_size: int
    content_md5: str

    def expired(self) -> bool:
        return self.expires_at <= datetime.now(timezone.utc)


def _get_ticket(client, job_id: str, token: str, source: ExternalSourceFile, origins) -> _Ticket:
    try:
        response = client.get(
            f"{TICKET_ROOT}/{job_id}/inputs/source-ticket",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            follow_redirects=False,
        )
    except httpx.TransportError as error:
        raise _TemporaryDownloadError(
            f"source ticket request failed: {type(error).__name__}"
        ) from None
    if response.status_code == 401:
        raise SourceTicketError(
            "source ticket credential is invalid or expired", "SOURCE_GRANT_EXPIRED"
        )
    if response.status_code == 404:
        raise SourceTicketError("source ticket is unavailable for this job", "SOURCE_UNAVAILABLE")
    if response.status_code in RETRYABLE_STATUS:
        raise _TemporaryDownloadError(
            f"source ticket endpoint returned HTTP {response.status_code}"
        )
    if response.status_code != 200:
        raise SourceDownloadError(f"source ticket endpoint returned HTTP {response.status_code}")
    try:
        ticket = _Ticket.model_validate(response.json())
        url = httpx.URL(ticket.url)
        origin = f"{url.scheme}://{url.netloc.decode('ascii').lower()}"
        if (
            ticket.method != "GET"
            or ticket.expires_at.utcoffset() is None
            or ticket.file_size != source.file_size
            or ticket.content_md5.lower() != source.content_md5
            or url.scheme != "https"
            or url.userinfo
            or url.fragment
            or origin not in origins
            or token in url.params.values()
            or token in url.path.split("/")
            or any(
                key.lower() in FORBIDDEN_HEADERS
                or token in (value.strip(), value.partition(" ")[2].strip())
                for key, value in ticket.headers.items()
            )
        ):
            raise ValueError
        headers = httpx.Headers(ticket.headers)
        if headers.get("Accept-Encoding", "identity").lower() != "identity":
            raise ValueError
    except (ValueError, TypeError, httpx.InvalidURL):
        raise SourceDownloadError("invalid source ticket or inconsistent file identity") from None
    if ticket.expired():
        raise _TemporaryDownloadError("source ticket was already expired")
    return ticket


def _response_end(response, offset, size):
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise SourceDownloadError("source returned an encoded representation")
    if response.status_code == 206:
        match = CONTENT_RANGE.fullmatch(response.headers.get("Content-Range", ""))
        if not match:
            raise SourceDownloadError("source returned an invalid Content-Range")
        first, last, total = map(int, match.groups())
        if first != offset or total != size or not first <= last < size:
            raise SourceDownloadError("source returned an invalid Content-Range")
        end = last + 1
    elif offset:
        raise SourceDownloadError("source ignored a required byte range")
    else:
        end = size
    length = response.headers.get("Content-Length")
    if length is not None and (not length.isdigit() or int(length) != end - offset):
        raise SourceDownloadError("source response length does not match its byte range")
    return end


def download_ticketed(
    tickets: httpx.Client,
    objects: httpx.Client,
    *,
    job_id: str,
    token: str,
    source: ExternalSourceFile,
    origins: frozenset[str],
    destination: Path,
    attempts: int,
    deadline_seconds: float,
    progress: Callable[[int, int], None],
    checkpoint: Callable[[], None],
) -> str:
    """Use the written prefix as the only offset, and publish only verified bytes."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id) or not re.fullmatch(r"[!-~]+", token):
        raise SourceDownloadError("invalid source ticket job or credential")
    size = source.file_size
    started = time.monotonic()

    def check():
        if time.monotonic() - started >= deadline_seconds:
            raise SourceDownloadError("source download exceeded its bounded time budget")

    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".ticket.part")
    ticket = None
    failures = 0
    private = _private_http.set(True)
    try:
        # Owned exclusively by the worker's existing per-job lease. The file
        # length, unlike a preallocated range file, is a contiguous prefix.
        fd = os.open(partial, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > size:
                raise SourceDownloadError("invalid local source checkpoint")
            offset = stream.seek(0, os.SEEK_END)
            etag = None
            while offset < size:
                check()
                checkpoint()
                previous = offset
                try:
                    if ticket is None or ticket.expired():
                        ticket = _get_ticket(tickets, job_id, token, source, origins)
                    headers = httpx.Headers(ticket.headers)
                    headers.setdefault("Accept-Encoding", "identity")
                    if offset:
                        headers["Range"] = f"bytes={offset}-"
                        if etag and not etag.startswith("W/"):
                            headers["If-Range"] = etag
                    with objects.stream(
                        "GET",
                        ticket.url,
                        headers=headers,
                        follow_redirects=False,
                    ) as response:
                        status = response.status_code
                        if status in (401, 403):
                            ticket = None
                            raise _TemporaryDownloadError(
                                f"OSS read authorization returned HTTP {status}"
                            )
                        if status in RETRYABLE_STATUS:
                            raise _TemporaryDownloadError(f"OSS read returned HTTP {status}")
                        if status not in (200, 206):
                            raise SourceDownloadError(f"OSS read returned HTTP {status}")
                        end = _response_end(response, offset, size)
                        current_etag = response.headers.get("ETag")
                        if etag and current_etag and etag != current_etag:
                            raise SourceDownloadError("source object changed during download")
                        etag = etag or current_etag
                        for block in response.iter_bytes():
                            check()
                            if offset + len(block) > end:
                                raise SourceDownloadError(
                                    "source response exceeds requested length"
                                )
                            stream.write(block)
                            offset += len(block)
                            progress(offset, size)
                    if offset != end:
                        raise _TemporaryDownloadError(
                            "OSS response ended before its declared length"
                        )
                    failures = 0
                except (httpx.TransportError, _TemporaryDownloadError) as error:
                    if offset == size:
                        break  # The connection closed after delivering all bytes.
                    stream.flush()
                    failures = 1 if offset > previous else failures + 1
                    if failures >= attempts:
                        reason = (
                            str(error)
                            if isinstance(error, _TemporaryDownloadError)
                            else type(error).__name__
                        )
                        raise SourceDownloadError(
                            f"source download stopped at byte {offset}: {reason}"
                        ) from None
                    time.sleep(min(2 ** (failures - 1), 16))
            checkpoint()
            stream.seek(0)
            md5, sha256 = hashlib.md5(usedforsecurity=False), hashlib.sha256()
            for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
                check()
                md5.update(block)
                sha256.update(block)
            if os.fstat(stream.fileno()).st_size != size or md5.hexdigest() != source.content_md5:
                raise SourceDownloadError("source file size or MD5 does not match its declaration")
        partial.replace(destination)
        return sha256.hexdigest()
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    finally:
        _private_http.reset(private)
