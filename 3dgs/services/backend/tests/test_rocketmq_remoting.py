import json

import httpx
from fastapi.testclient import TestClient
from test_rocketmq_bridge import config, task

from gsplat_service.rocketmq_bridge import Bridge, RemotingBroker, make_app

SECRET = "test-remoting-local-token-0123456789"
AUTH = {"Authorization": f"Bearer {SECRET}"}


def test_cancel_before_task_survives_restart_without_dispatch(tmp_path):
    value = task()
    key = value["job_id"]
    path = "/_remoting/cancellations/" + key
    calls = []

    def backend(request):
        calls.append(request)
        return httpx.Response(404, json={"detail": "platform job not found"})

    cfg = config(tmp_path)
    broker = RemotingBroker(39202, SECRET)
    first = Bridge(cfg, broker, transport=httpx.MockTransport(backend))
    with TestClient(make_app(first, background=False)) as client:
        assert client.post(path, json={"job_id": key}).status_code == 401
        assert client.post(path, headers=AUTH, json={"job_id": "different"}).status_code == 422
        assert client.post(path, headers=AUTH, json={"job_id": key}).status_code == 204

    second = Bridge(cfg, broker, transport=httpx.MockTransport(backend))
    with TestClient(make_app(second, background=False)) as client:
        assert client.post("/_remoting/tasks/" + key, headers=AUTH, json=value).status_code == 204
        assert client.post(path, headers=AUTH, json={"job_id": key}).status_code == 204
    second.process_cancel()
    second.dispatch()
    assert second.store.pending() is None
    assert second.store.pending_cancel() is None
    assert [request.url.path for request in calls] == ["/v1/3dgs/mq-cancellations/" + key]


def test_cancel_during_dispatch_retries_missing_native_job_and_suppresses_late_result(tmp_path):
    value = task()
    key = value["job_id"]
    cfg = config(tmp_path)
    attempts = []
    publications = []

    def publish(request):
        publications.append(request)
        return httpx.Response(204)

    def backend(request):
        if request.url.path.endswith("/" + key) and request.method == "GET":
            return httpx.Response(404)
        if request.url.path == "/v1/3dgs/jobs":
            bridge.accept_cancel(key, json.dumps({"job_id": key}))
            bridge.process_cancel()
            return httpx.Response(200, json={"accepted": True, "external_job_id": "native"})
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(404, json={"detail": "platform job not found"})
        return httpx.Response(200, json={"accepted": True, "job_id": key})

    broker = RemotingBroker(39202, SECRET, transport=httpx.MockTransport(publish))
    bridge = Bridge(cfg, broker, transport=httpx.MockTransport(backend))
    bridge.accept_task(key, json.dumps(value))
    bridge.dispatch()
    assert len(attempts) == 1
    with bridge.store.open(write=True) as db:
        db.execute("UPDATE cancellations SET retry_at=0")
    bridge.process_cancel()
    assert len(attempts) == 2
    assert bridge.store.pending_cancel() is None
    bridge.store.record({
        "job_id": key, "dataset_id": value["dataset_id"], "external_job_id": "native",
        "status": "failed",
    })
    bridge.publish()
    assert not publications


def test_remoting_result_is_marked_sent_only_after_send_confirmation(tmp_path):
    value = task()
    key = value["job_id"]
    attempts = []

    def upstream(request):
        assert request.url.path == "/results/" + key
        assert request.headers["Authorization"] == AUTH["Authorization"]
        attempts.append(request.content)
        return httpx.Response(204 if len(attempts) > 1 else 200)

    cfg = config(tmp_path)
    broker = RemotingBroker(39202, SECRET, transport=httpx.MockTransport(upstream))
    bridge = Bridge(cfg, broker)
    bridge.accept_task(key, json.dumps(value))
    bridge.reject(key, value["dataset_id"], "SOURCE_GRANT_EXPIRED")
    bridge.publish()
    with bridge.store.open(write=True) as db:
        assert db.execute("SELECT sent FROM jobs").fetchone()[0] == 0
        db.execute("UPDATE jobs SET retry_result_at=0")
    Bridge(cfg, broker).publish()
    with bridge.store.open() as db:
        assert db.execute("SELECT sent FROM jobs").fetchone()[0] == 1
    assert len(attempts) == 2 and attempts[0] == attempts[1]
