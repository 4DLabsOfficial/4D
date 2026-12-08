import hashlib
import json
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from gsplat_service.external_protocol import OUTPUT_SPECS, ExternalJobIO, ExternalProtocolError
from gsplat_service.rocketmq_bridge import (
    Bridge,
    BridgeConfig,
    InvalidMessage,
    make_app,
    parse_job,
    route_through_public_proxy,
)


def test_public_proxy_routes_preserve_broker_and_queue_identity():
    protocol = pytest.importorskip("rocketmq.grpc_protocol")
    service = pytest.importorskip("rocketmq.grpc_protocol.service_pb2")
    defaults = protocol.Endpoints(scheme=protocol.AddressScheme.DOMAIN_NAME)
    defaults.addresses.add(host="gateway.example.test", port=443)
    original = service.QueryRouteResponse()
    queue = original.message_queues.add(id=7)
    queue.broker.name = "private-broker"
    queue.broker.endpoints.addresses.add(host="10.0.0.9", port=8081)
    source = Future()
    client = SimpleNamespace(rpc_client=SimpleNamespace(query_topic_route_async=lambda: source))
    route_through_public_proxy(client, defaults)
    routed = client.rpc_client.query_topic_route_async()
    assert not routed.done()
    source.set_result(original)
    endpoint = routed.result().message_queues[0]
    assert (endpoint.id, endpoint.broker.name) == (7, "private-broker")
    assert endpoint.broker.endpoints == defaults
    assert queue.broker.endpoints.addresses[0].host == "10.0.0.9"


def config(tmp_path):
    return BridgeConfig(
        tmp_path / "broker" / "outbox.sqlite",
        "http://127.0.0.1:39200",
        "fixture-api-token",
        39201,
        "fixture-key-of-at-least-32-characters",
        frozenset({"https://storage.example.test"}),
        frozenset({"https://platform.example.test"}),
    )


def task():
    return {
        "job_id": "test-job-1",
        "dataset_id": 31,
        "dataset_name": "fixture",
        "source_type": "three_dgs",
        "source_format": "video_mp4",
        "result_transport": "rocketmq",
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "input": {
            "type": "presigned_get_files",
            "files": [
                {
                    "role": "source_video",
                    "relative_path": "source.mp4",
                    "object_key": "raw/source.mp4",
                    "url": "https://storage.example.test/raw/source.mp4?signature=fixture",
                    "method": "GET",
                    "content_type": "video/mp4",
                    "file_size": 7,
                    "content_md5": hashlib.md5(b"fixture", usedforsecurity=False).hexdigest(),
                    "required": True,
                }
            ],
        },
        "upload": {"url": "https://platform.example.test/job/test-job-1/outputs", "method": "POST"},
    }


def message(value):
    return SimpleNamespace(keys={value["job_id"]}, body=json.dumps(value).encode())


def test_dispatch_is_durable_before_ack_and_duplicate_cannot_change_input(tmp_path):
    value = task()
    deliveries = iter([message(value), message(value), message({**value, "dataset_id": 32})])
    admitted = []
    settings = config(tmp_path)

    def ack(_):
        restored = Bridge(settings, broker)
        assert restored.store.pending()["id"] == value["job_id"]
        admitted.append(value["job_id"])

    def upstream(request):
        if request.method == "GET":
            return httpx.Response(404)
        stored = json.loads(request.content)
        assert stored["result_transport"] == "rocketmq"
        assert stored["callback"]["url"] == f"http://127.0.0.1:39201/result/{value['job_id']}"
        assert request.headers["Authorization"] == "Bearer fixture-api-token"
        return httpx.Response(200, json={"accepted": True, "external_job_id": "fixture-native-id"})

    broker = SimpleNamespace(receive=lambda: next(deliveries), ack=ack)
    bridge = Bridge(settings, broker, transport=httpx.MockTransport(upstream))
    for _ in range(3):
        bridge.consume()
    assert admitted == [value["job_id"]] * 2
    bridge.dispatch()
    assert bridge.store.pending() is None
    with bridge.store.open() as db:
        row = db.execute("SELECT * FROM jobs").fetchone()
        assert (
            row["request"] is None
            and row["dataset"] == 31
            and row["external_id"] == "fixture-native-id"
        )


def test_outbox_restarts_and_replays_exact_bytes(tmp_path):
    attempts = []

    def publish(key, body):
        attempts.append((key, body))
        if len(attempts) == 1:
            raise TimeoutError("Broker acknowledgement lost after sending")

    settings = config(tmp_path)
    broker = SimpleNamespace(publish=publish)
    bridge = Bridge(settings, broker)
    value = task()
    key = value["job_id"]
    bridge.store.accept(*parse_job(settings, key, message(value).body))
    payload = {
        "job_id": key,
        "dataset_id": 31,
        "external_job_id": "owned-id",
        "status": "failed",
        "error": {"code": "SFM_FAILED", "message": "sensitive fixture not forwarded"},
    }
    with TestClient(make_app(bridge, background=False)) as client:
        auth = {"Authorization": "Bearer " + settings.callback_token(key)}
        route = f"/result/{key}"
        assert client.post(route, json=payload).status_code == 401
        assert client.post(route, json=payload, headers=auth).status_code == 200
        assert (
            client.post(
                route, json={**payload, "metrics": {"duration_sec": 29}}, headers=auth
            ).status_code
            == 200
        )
        assert (
            client.post(
                route, json={**payload, "external_job_id": "other-id"}, headers=auth
            ).status_code
            == 409
        )
    bridge.publish()
    with bridge.store.open(write=True) as db:
        db.execute("UPDATE jobs SET retry_result_at=0")
    restored = Bridge(settings, broker)
    restored.publish()
    assert attempts[0] == attempts[1]
    assert b"sensitive" not in attempts[1][1]
    assert restored.store.pending(result=True) is None


@pytest.mark.parametrize("change", ["callback", "foreign_url", "wrong_transport"])
def test_rejects_wrong_transport_or_unapproved_endpoint(tmp_path, change):
    value = task()
    if change == "callback":
        value["callback"] = {"url": "https://unapproved.example.test"}
    elif change == "wrong_transport":
        value["result_transport"] = "http"
    else:
        value["input"]["files"][0]["url"] = "https://unapproved.example.test/source"
    with pytest.raises(InvalidMessage):
        parse_job(config(tmp_path), value["job_id"], message(value).body)


def test_reissues_expired_tickets_without_reputting_the_first_output(tmp_path):
    value = task()
    request, _ = parse_job(config(tmp_path), value["job_id"], message(value).body)
    local = tmp_path / "native-id"
    local.mkdir()
    metadata = {}
    for role, (relative_path, content_type) in OUTPUT_SPECS.items():
        path = local / role
        path.write_bytes(role.encode())
        metadata[role] = {
            "role": role,
            "relative_path": relative_path,
            "content_type": content_type,
            "file_size": path.stat().st_size,
            "required": True,
            "content_md5": hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest(),
        }
    descriptors = list(metadata.values())
    files = {role: {**item, "path": local / role} for role, item in metadata.items()}
    io = ExternalJobIO(SimpleNamespace(jobs_dir=tmp_path, external_http_timeout_seconds=10), None)
    declarations, successes = [], []

    def run(_job, _label, send):
        def respond(req):
            if req.method == "POST":
                declarations.append(json.loads(req.content))
                tickets = [
                    {
                        "role": role,
                        "method": "PUT",
                        "object_key": f"result/{role}",
                        "url": f"https://storage.example.test/result/{role}",
                        "headers": {"X-Grant": str(len(declarations))},
                    }
                    for role in OUTPUT_SPECS
                ]
                return httpx.Response(
                    200,
                    json={
                        "files": tickets,
                        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                    },
                )
            role = req.url.path.split("/")[-1]
            assert req.content == role.encode()
            if role == "gaussian_sog" and req.headers["X-Grant"] == "1":
                raise ExternalProtocolError(
                    "Expired lease", "OUTPUT_UPLOAD_FAILED", http_status=403
                )
            successes.append(role)
            return httpx.Response(200)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            return send(client)

    io._publication_request = run
    outputs = io._upload_mq_outputs("native-id", request, descriptors, files)
    assert len(outputs) == 3 and successes == list(OUTPUT_SPECS)
    assert len(declarations) == 2 and declarations[0] == declarations[1]
    assert io._upload_mq_outputs("native-id", request, descriptors, files) == outputs
    assert len(declarations) == 2 and len(successes) == 3
