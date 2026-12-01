from __future__ import annotations

import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from gsplat_service.source_download import DownloadPolicy, SourceDownloadError, download_verified

URL = "https://storage.test/source.zip?signature=DO_NOT_LOG"
PAYLOAD = bytes(range(256)) * 1543


class BytesThenError(httpx.SyncByteStream):
    def __init__(self, payload, error=None):
        self.payload, self.error = payload, error

    def __iter__(self):
        yield self.payload
        if self.error:
            raise self.error


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr("gsplat_service.source_download.time.sleep", lambda seconds: None)


def perform(tmp_path: Path, handler, payload=PAYLOAD, **kwargs):
    policy = kwargs.pop("policy", DownloadPolicy(attempts=3, range_bytes=65536))
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        destination = tmp_path / "input.zip"
        sha = download_verified(
            client,
            URL,
            {"X-Signed": "unchanged"},
            destination,
            size=len(payload),
            md5=hashlib.md5(payload).hexdigest(),
            policy=policy,
            **kwargs,
        )
    assert sha == hashlib.sha256(payload).hexdigest()
    assert destination.read_bytes() == payload
    assert not (tmp_path / "input.zip.download.part").exists()


def range_response(request, payload=PAYLOAD, **headers):
    assert str(request.url) == URL
    assert request.headers["x-signed"] == "unchanged"
    assert "authorization" not in request.headers
    assert request.headers["accept-encoding"] == "identity"
    start, end = map(int, request.headers["range"].removeprefix("bytes=").split("-"))
    return httpx.Response(
        206,
        content=payload[start : end + 1],
        headers={
            "Content-Range": f"bytes {start}-{end}/{len(payload)}",
            "ETag": '"immutable"',
            **headers,
        },
    )


def test_large_file_uses_exact_ranges_and_parallel_connections(tmp_path):
    ranges, thread_ids, observations = [], set(), []
    mutex = threading.Lock()

    def handler(request):
        with mutex:
            ranges.append(request.headers["range"])
            thread_ids.add(threading.get_ident())
        return range_response(request)

    perform(tmp_path, handler, progress=lambda done, total: observations.append((done, total)))
    assert ranges[0] == "bytes=0-65535"
    assert len(thread_ids) >= 2
    assert observations[-1] == (len(PAYLOAD), len(PAYLOAD))
    assert all(a[0] <= b[0] for a, b in zip(observations, observations[1:], strict=False))


def test_partial_stream_resumes_from_written_offset(tmp_path):
    requests = []
    payload = PAYLOAD[:100000]  # Normal full GET, followed by a resume range.

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            assert "range" not in request.headers
            return httpx.Response(
                200,
                headers={"Content-Length": str(len(payload)), "ETag": '"v1"'},
                stream=BytesThenError(payload[:70000], httpx.RemoteProtocolError("closed")),
            )
        assert request.headers["range"] == "bytes=65536-99999"
        assert request.headers["if-range"] == '"v1"'
        return httpx.Response(
            206,
            content=payload[65536:],
            headers={
                "Content-Range": "bytes 65536-99999/100000",
                "ETag": '"v1"',
            },
        )

    perform(tmp_path, handler, payload)
    assert len(requests) == 2


def test_interrupted_parallel_range_resumes_without_redownloading_other_ranges(tmp_path):
    counts = {}
    mutex = threading.Lock()

    def handler(request):
        key = request.headers["range"]
        with mutex:
            counts[key] = counts.get(key, 0) + 1
            count = counts[key]
        if key == "bytes=65536-131071" and count == 1:
            return httpx.Response(
                206,
                headers={
                    "Content-Range": f"bytes 65536-131071/{len(PAYLOAD)}",
                    "ETag": '"immutable"',
                },
                stream=BytesThenError(PAYLOAD[65536:97536], httpx.ReadError("lost")),
            )
        return range_response(request)

    perform(tmp_path, handler)
    assert counts["bytes=65536-131071"] == 2
    assert counts["bytes=0-65535"] == 1


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_retryable_http_status(tmp_path, status):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(status)
        return httpx.Response(200, content=b"abc")

    perform(tmp_path, handler, b"abc")
    assert calls == 2


@pytest.mark.parametrize("status", [301, 302, 400, 401, 403, 404, 416])
def test_permanent_http_errors_are_not_retried_or_redirected(tmp_path, status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "https://untrusted.test/"})

    with pytest.raises(SourceDownloadError, match=f"HTTP {status}") as error:
        perform(tmp_path, handler)
    assert len(calls) == 1
    assert "DO_NOT_LOG" not in str(error.value)
    assert not (tmp_path / "input.zip").exists()
    assert not (tmp_path / "input.zip.download.part").exists()


@pytest.mark.parametrize("problem", ["range", "length", "encoding", "etag", "corruption"])
def test_reject_inconsistent_source(tmp_path, problem):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        response = range_response(request)
        if calls > 1 or problem != "etag":
            if problem == "range":
                response.headers["Content-Range"] = f"bytes 1-65536/{len(PAYLOAD)}"
            elif problem == "length":
                response.headers["Content-Length"] = "4"
            elif problem == "encoding":
                response.headers["Content-Encoding"] = "gzip"
            elif problem == "etag":
                response.headers["ETag"] = '"different"'
            else:
                response._content = b"!" * len(response.content)
                response.stream = httpx.ByteStream(response._content)
        return response

    with pytest.raises(SourceDownloadError):
        perform(tmp_path, handler)
    assert not (tmp_path / "input.zip").exists()


def test_server_ignoring_initial_range_falls_back_to_full_get(tmp_path):
    perform(tmp_path, lambda request: httpx.Response(200, content=PAYLOAD))


def test_server_ignoring_resume_range_restarts_instead_of_appending(tmp_path):
    calls = 0
    payload = PAYLOAD[:100000]

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200, stream=BytesThenError(payload[:70000], httpx.ReadError("closed"))
            )
        assert request.headers["range"] == "bytes=65536-99999"
        return httpx.Response(200, content=payload)

    perform(tmp_path, handler, payload)
    assert calls == 2


def test_transport_retries_are_bounded_and_sanitized(tmp_path):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("failed " + URL)

    with pytest.raises(SourceDownloadError, match="after 3 attempts") as error:
        perform(tmp_path, handler)
    assert calls == 3 and "DO_NOT_LOG" not in str(error.value)


def test_full_file_md5_required(tmp_path):
    with pytest.raises(SourceDownloadError, match="MD5"):
        perform(tmp_path, lambda request: httpx.Response(200, content=b"BAD"), b"abc")


def test_short_body_retries_then_fails(tmp_path):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, stream=BytesThenError(b"a"))

    with pytest.raises(SourceDownloadError, match="after 3 attempts"):
        perform(tmp_path, handler, b"abc")
    assert calls == 3


def test_real_http_disconnect_is_resumed_and_verified(tmp_path):
    calls = []
    payload = PAYLOAD[:100000]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requested = self.headers.get("Range")
            calls.append(requested)
            if requested is None:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload[:70000])
                self.wfile.flush()
                self.close_connection = True
            else:
                assert requested == "bytes=65536-99999"
                self.send_response(206)
                self.send_header("Content-Range", "bytes 65536-99999/100000")
                self.send_header("Content-Length", str(len(payload) - 65536))
                self.end_headers()
                self.wfile.write(payload[65536:])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(trust_env=False) as client:
            target = tmp_path / "real.zip"
            actual = download_verified(
                client,
                f"http://127.0.0.1:{server.server_port}/input.zip",
                {},
                target,
                size=len(payload),
                md5=hashlib.md5(payload).hexdigest(),
                policy=DownloadPolicy(attempts=2),
            )
        assert actual == hashlib.sha256(payload).hexdigest()
        assert target.read_bytes() == payload
        assert calls == [None, "bytes=65536-99999"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
