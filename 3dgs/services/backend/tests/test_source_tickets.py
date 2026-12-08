from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_external_protocol import TOKEN, external_request, make_service

from gsplat_service import external_protocol
from gsplat_service.api import create_app
from gsplat_service.external_protocol import ExternalJobIO
from gsplat_service.models import ExternalJob
from gsplat_service.rocketmq_bridge import Bridge, BridgeConfig, parse_job
from gsplat_service.schemas import ExternalTicketFile
from gsplat_service.source_download import SourceDownloadError
from gsplat_service.source_tickets import TICKET_ROOT, SourceTicketError, download_ticketed

JOB = "test-ticket-job"
CREDENTIAL = "only-the-platform-may-receive-this-credential"
OSS_ORIGIN = "https://pipeaas.oss-cn-hangzhou.aliyuncs.com"
OSS = OSS_ORIGIN + "/source.mp4?signature="
PAYLOAD = bytes(range(251)) * 424


def descriptor(body=PAYLOAD):
    return {
        "role": "source_video",
        "relative_path": "source.mp4",
        "content_type": "video/mp4",
        "file_size": len(body),
        "content_md5": hashlib.md5(body, usedforsecurity=False).hexdigest(),
        "required": True,
    }


def grant(body=PAYLOAD, signature="first", **extra):
    return {
        "url": OSS + signature,
        "method": "GET",
        "headers": {"X-Signed-Header": "from-oss-ticket"},
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "file_size": len(body),
        "content_md5": descriptor(body)["content_md5"],
    } | extra


class InterruptedStream(httpx.SyncByteStream):
    def __iter__(self):
        yield PAYLOAD[:4137]
        raise httpx.ReadError("connection closed with a private request URL")


def run_download(tmp_path, ticket_handler, object_handler, **kwargs):
    with (
        httpx.Client(
            transport=httpx.MockTransport(ticket_handler), follow_redirects=True
        ) as tickets,
        httpx.Client(
            transport=httpx.MockTransport(object_handler), follow_redirects=True
        ) as objects,
    ):
        return download_ticketed(
            tickets,
            objects,
            job_id=JOB,
            token=CREDENTIAL,
            source=ExternalTicketFile.model_validate(descriptor()),
            origins=frozenset({OSS_ORIGIN}),
            destination=tmp_path / "input.mp4",
            attempts=3,
            deadline_seconds=90,
            progress=kwargs.pop("progress", lambda *_: None),
            checkpoint=kwargs.pop("checkpoint", lambda: None),
            **kwargs,
        )


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr("gsplat_service.source_tickets.time.sleep", lambda seconds: None)


def test_renews_rejected_oss_link_and_continues_at_exact_byte(tmp_path, caplog):
    calls = []
    offsets = []
    caplog.set_level("INFO", logger="httpx")

    def issue(request):
        assert str(request.url) == f"{TICKET_ROOT}/{JOB}/inputs/source-ticket"
        assert request.method == "GET"
        assert request.headers["authorization"] == f"Bearer {CREDENTIAL}"
        signature = "first" if not calls else "fresh"
        calls.append(("ticket", signature))
        return httpx.Response(200, json=grant(signature=signature))

    def read(request):
        assert request.url.host == "pipeaas.oss-cn-hangzhou.aliyuncs.com"
        assert request.headers["x-signed-header"] == "from-oss-ticket"
        assert "authorization" not in request.headers
        signature = request.url.params["signature"]
        calls.append(("oss", signature))
        if len(calls) == 2:
            assert "range" not in request.headers
            return httpx.Response(
                200, headers={"Content-Length": str(len(PAYLOAD))}, stream=InterruptedStream()
            )
        assert request.headers["range"] == "bytes=4137-"
        if signature == "first":
            return httpx.Response(403)
        return httpx.Response(
            206,
            content=PAYLOAD[4137:],
            headers={
                "Content-Range": f"bytes 4137-{len(PAYLOAD) - 1}/{len(PAYLOAD)}",
            },
        )

    digest = run_download(tmp_path, issue, read, progress=lambda done, _: offsets.append(done))
    assert calls == [
        ("ticket", "first"),
        ("oss", "first"),
        ("oss", "first"),
        ("ticket", "fresh"),
        ("oss", "fresh"),
    ]
    assert offsets == [4137, len(PAYLOAD)]
    assert digest == hashlib.sha256(PAYLOAD).hexdigest()
    assert (tmp_path / "input.mp4").read_bytes() == PAYLOAD
    assert not (tmp_path / "input.mp4.ticket.part").exists()
    assert CREDENTIAL not in caplog.text and "?signature=" not in caplog.text


def test_refreshes_locally_expired_ticket_before_http(tmp_path):
    grants = []
    object_requests = []

    def issue(_):
        grants.append(True)
        if len(grants) == 1:
            return httpx.Response(
                200,
                json=grant(
                    expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
                ),
            )
        return httpx.Response(200, json=grant(signature="fresh"))

    def read(request):
        object_requests.append(request.url.params["signature"])
        return httpx.Response(200, content=PAYLOAD)

    run_download(tmp_path, issue, read)
    assert len(grants) == 2 and object_requests == ["fresh"]


@pytest.mark.parametrize(
    "status,code", [(401, "SOURCE_GRANT_EXPIRED"), (404, "SOURCE_UNAVAILABLE")]
)
def test_does_not_retry_a_revoked_or_expired_ticket_credential(tmp_path, status, code):
    calls = []

    def issue(request):
        calls.append(request)
        return httpx.Response(status)

    with pytest.raises(SourceTicketError) as error:
        run_download(tmp_path, issue, lambda _: pytest.fail("unexpected OSS access"))
    assert error.value.code == code and len(calls) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"content_md5": "0" * 32},
        {"file_size": 1},
        {"url": "https://unexpected.example.test/object"},
        {"url": "http://pipeaas.oss-cn-hangzhou.aliyuncs.com/object"},
        {"headers": {"Range": "bytes=1-"}},
        {"headers": {"Authorization": "bearer " + CREDENTIAL}},
        {"url": OSS + CREDENTIAL},
    ],
)
def test_rejects_an_unsafe_or_mismatched_ticket(tmp_path, overrides):
    with pytest.raises(SourceDownloadError, match="invalid source ticket"):
        run_download(
            tmp_path,
            lambda _: httpx.Response(200, json=grant(**overrides)),
            lambda _: pytest.fail("unexpected OSS access"),
        )
    assert not (tmp_path / "input.mp4").exists()


@pytest.mark.parametrize("problem", ["invalid_range", "ignored_range", "body_changed", "redirect"])
def test_never_appends_an_invalid_range_or_publishes_unverified_data(tmp_path, problem):
    requests = []

    def read(request):
        requests.append(request)
        if problem == "redirect":
            return httpx.Response(302, headers={"Location": "https://unexpected.test/file"})
        if problem == "body_changed":
            return httpx.Response(200, content=b"!" * len(PAYLOAD))
        if len(requests) == 1:
            return httpx.Response(200, stream=InterruptedStream())
        if problem == "ignored_range":
            return httpx.Response(200, content=PAYLOAD)
        return httpx.Response(
            206,
            content=PAYLOAD[4137:],
            headers={
                "Content-Range": f"bytes 4138-{len(PAYLOAD) - 1}/{len(PAYLOAD)}",
            },
        )

    with pytest.raises(SourceDownloadError):
        run_download(tmp_path, lambda _: httpx.Response(200, json=grant()), read)
    assert len(requests) == (1 if problem in {"body_changed", "redirect"} else 2)
    assert not any(tmp_path.iterdir())


def envelope(video):
    raw = external_request(video, job_id=JOB)
    raw.pop("expires_at")
    raw.pop("callback")
    raw["result_transport"] = "rocketmq"
    raw["upload"]["url"] = (
        "https://pipeaas.tokenfair.cn/4d/internal/3dgs/jobs/test-ticket-job/outputs"
    )
    raw["input"] = {
        "type": "job_download_ticket",
        "token": CREDENTIAL,
        "files": [descriptor(video.read_bytes())],
    }
    return raw


def bridge_config(tmp_path):
    return BridgeConfig(
        tmp_path / "bridge" / "outbox.sqlite",
        "http://127.0.0.1:39200",
        "fixture-mq-backend-token-with-at-least-32-characters",
        39201,
        "fixture-callback-key-with-at-least-32-characters",
        frozenset({OSS_ORIGIN}),
        frozenset({"https://pipeaas.tokenfair.cn"}),
    )


def test_bridge_and_native_worker_accept_ticket_only_at_download(
    tmp_path, sample_video, monkeypatch
):
    _, settings, queued = make_service(tmp_path)
    config = bridge_config(tmp_path)
    settings.mq_bridge_api_token = type(settings.mq_bridge_api_token)(config.backend_token)
    settings.source_reuse_enabled = True
    raw = envelope(sample_video)
    raw_bytes = json.dumps(raw).encode()
    request, fingerprint = parse_job(config, JOB, raw_bytes)
    assert request.expires_at is None and CREDENTIAL not in repr(request)
    renewed = raw | {"input": raw["input"] | {"token": "different-opaque-token"}}
    assert parse_job(config, JOB, json.dumps(renewed).encode())[1] == fingerprint

    with TestClient(
        create_app(settings, enqueue_job=lambda value: queued.append(value) or value)
    ) as api:

        def route(req):
            response = api.request(
                req.method, req.url.path, headers=req.headers, content=req.read()
            )
            return httpx.Response(response.status_code, json=response.json())

        acks = []
        broker = SimpleNamespace(
            receive=lambda: SimpleNamespace(keys={JOB}, body=raw_bytes),
            ack=lambda _: acks.append(JOB),
        )
        bridge = Bridge(config, broker, transport=httpx.MockTransport(route))
        bridge.consume()
        bridge.consume()
        bridge.dispatch()
        assert acks == [JOB, JOB] and len(queued) == 1
        native = queued[0]
        with api.app.state.session_factory() as db:
            external = db.get(ExternalJob, JOB)
            assert json.loads(external.request_json)["input"]["token"] == CREDENTIAL
            assert external.dataset_id == "4dlabs:104"

        requests = []

        def transfer(req):
            requests.append(req.url.host)
            if req.url.host == "pipeaas.tokenfair.cn":
                assert req.headers["authorization"] == f"Bearer {CREDENTIAL}"
                return httpx.Response(200, json=grant(sample_video.read_bytes()))
            assert req.url.host == "pipeaas.oss-cn-hangzhou.aliyuncs.com"
            assert "authorization" not in req.headers
            return httpx.Response(200, content=sample_video.read_bytes())

        class LocalHttp:
            def __getattr__(self, name):
                return getattr(httpx, name)

            def Client(self, **kwargs):
                return httpx.Client(transport=httpx.MockTransport(transfer), **kwargs)

        monkeypatch.setattr(external_protocol, "httpx", LocalHttp())
        output = settings.jobs_dir / native / "source"
        assert requests == []
        result = ExternalJobIO(settings, api.app.state.session_factory).download_source(
            native, output
        )
        assert result.read_bytes() == sample_video.read_bytes()
        assert requests == ["pipeaas.tokenfair.cn", "pipeaas.oss-cn-hangzhou.aliyuncs.com"]


def test_invalid_ticket_body_does_not_echo_tokens(tmp_path, sample_video):
    api, _, queued = make_service(tmp_path)
    raw = envelope(sample_video)
    raw["input"]["files"] = None
    raw["callback"] = {"url": "http://127.0.0.1:39201/result/test-ticket-job", "method": "POST"}
    with api:
        response = api.post("/v1/3dgs/jobs", json=raw, headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 422 and CREDENTIAL not in response.text and not queued
