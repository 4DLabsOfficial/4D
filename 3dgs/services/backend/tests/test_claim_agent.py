"""Demand-driven consumer tests using only a local outbox and simulated capacity."""

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_rocketmq_bridge import config, message, task

from gsplat_service.claim_agent import Agent, from_env
from gsplat_service.phase_scheduling import offers
from gsplat_service.phase_scheduling.hardware import Device, DeviceBudget
from gsplat_service.phase_scheduling.host import HostCapacity
from gsplat_service.rocketmq_bridge import (
    InvalidMessage,
    RemotingBroker,
    Store,
    make_app,
    parse_job,
)


def result():
    return dict(
        job_id="test-job-1",
        dataset_id=31,
        external_job_id="owned-id",
        status="failed",
        error={"code": "SFM_FAILED"},
    )


def test_local_receipts_survive_restart_and_cancellation(tmp_path):
    cfg = config(tmp_path)
    broker = RemotingBroker(40004, "b" * 32)
    path = tmp_path / "offer.json"
    path.write_text(json.dumps(dict(at=time.time(), node="one", jobs=[], cards=1, credits=1)))
    legacy = Store(cfg.database)
    args = parse_job(cfg, "test-job-1", message(task()).body)
    legacy.accept(*args)
    recovered = Agent(cfg, broker, node="one", capacity=path)
    assert not recovered.available()
    recovered.store.accept(*args)
    with pytest.raises(InvalidMessage):
        recovered.store.accept(args[0], "conflict")
    recovered.accept_cancel("test-job-1", b'{"job_id":"test-job-1"}')
    assert recovered.available()
    restarted = Agent(cfg, broker, node="one", capacity=path)
    restarted.store.accept(*args)
    assert restarted.store.pending() is None
    assert restarted.store.pending_cancel()["id"] == "test-job-1"


def test_no_shared_setup_and_only_one_agent_per_local_outbox(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    broker = RemotingBroker(40004, "b" * 32)
    monkeypatch.setenv("GSPLAT_AGENT_NODE", "one")
    monkeypatch.setenv("GSPLAT_AGENT_CAPACITY_FILE", str(tmp_path / "offer.json"))
    agent = from_env(cfg, broker)
    try:
        with pytest.raises(BlockingIOError):
            from_env(cfg, broker)
    finally:
        agent.lock.close()


def test_demand_rechecked_after_pull_and_failed_pull_ticket_expires(tmp_path):
    path = tmp_path / "offer.json"
    path.write_text(json.dumps(dict(at=time.time(), node="one", jobs=[], cards=1, credits=1)))

    def pull(request):
        path.write_text(json.dumps(dict(at=time.time(), node="one", jobs=[], cards=1, credits=0)))
        with pytest.raises(InvalidMessage, match="capacity"):
            agent.accept_task("test-job-1", message(task()).body)
        return httpx.Response(503)

    broker = RemotingBroker(40004, "b" * 32, transport=httpx.MockTransport(pull))
    agent = Agent(config(tmp_path), broker, node="one", capacity=path)
    with pytest.raises(httpx.HTTPStatusError):
        agent.consume()
    assert agent.store.pending() is None
    with pytest.raises(InvalidMessage, match="pending pull"):
        agent.accept_task("test-job-1", message(task()).body)


def test_loop_refills_after_publication_and_never_pulls_ahead(tmp_path):
    cfg = config(tmp_path)
    progress = threading.Event()
    refill = threading.Event()
    sent = threading.Event()
    errors = []
    posts = []
    capacity = tmp_path / "offer.json"
    capacity.write_text(json.dumps(dict(at=time.time(), node="one", jobs=[], cards=1, credits=1)))

    def pull(request):
        if request.url.path.startswith("/results/"):
            sent.set()
            return httpx.Response(204)
        if posts and not sent.is_set():
            errors.append("prefetched on a saturated host")
        if len(posts) == 2:
            return httpx.Response(200)
        key = f"test-job-{len(posts) + 1}"
        agent.accept_task(key, message(dict(task(), job_id=key)).body)
        return httpx.Response(204)

    def backend(req):
        if req.method == "GET":
            return httpx.Response(404)
        posts.append(json.loads(req.content)["job_id"])
        if len(posts) == 1:
            progress.set()
        else:
            refill.set()
        return httpx.Response(200, json={"accepted": True, "external_job_id": "owned-id"})

    broker = RemotingBroker(40004, "b" * 32, transport=httpx.MockTransport(pull))
    agent = Agent(
        cfg,
        broker,
        node="one",
        capacity=capacity,
        transport=httpx.MockTransport(backend),
    )
    with TestClient(make_app(agent)) as client:
        assert progress.wait(3)
        assert not refill.wait(0.7)
        auth = {"Authorization": "Bearer " + cfg.callback_token("test-job-1")}
        response = client.post("/result/test-job-1", json=result(), headers=auth)
        assert response.status_code == 200
        assert refill.wait(3)
    assert sent.is_set() and not errors
    assert posts == ["test-job-1", "test-job-2"]


def test_pull_with_reservations_and_no_automatic_prefetch(tmp_path):
    cfg = config(tmp_path)
    capacity = tmp_path / "offer.json"
    calls = []

    def pull(request):
        assert request.url.path == "/pull"
        calls.append(request.url.path)
        key = "test-job-" + str(len(calls))
        agent.accept_task(key, message(dict(task(), job_id=key)).body)
        with pytest.raises(InvalidMessage):
            agent.accept_task(key, message(dict(task(), job_id=key)).body)
        return httpx.Response(204)

    broker = RemotingBroker(40004, "b" * 32, transport=httpx.MockTransport(pull))

    def backend(req):
        if req.method == "GET":
            return httpx.Response(404)
        return httpx.Response(200, json={"accepted": True, "external_job_id": "abc"})

    agent = Agent(
        cfg,
        broker,
        node="one",
        capacity=capacity,
        transport=httpx.MockTransport(backend),
    )

    def offer(credits, jobs=()):
        capacity.write_text(
            json.dumps(dict(at=time.time(), node="one", jobs=jobs, cards=1, credits=credits))
        )
        agent.last_poll = -1
        agent.consume()

    offer(0)
    assert not calls
    offer(1)
    offer(1)
    assert len(calls) == 1
    agent.dispatch()
    offer(1)
    assert len(calls) == 1
    offer(1, ["abc"])
    assert len(calls) == 2
    with pytest.raises(InvalidMessage):
        agent.accept_task("test-job-1", message(task()).body)
    assert not agent.serial.locked()
    with agent.serial:
        offer(1, ["abc", "def"])
    assert len(calls) == 2


@pytest.mark.parametrize(
    "age,node,credits",
    [(7, "one", 1), (-1, "one", 1), (0, "two", 1), (0, "one", 2), (0, "one", True)],
)
def test_invalid_offer(tmp_path, age, node, credits):
    path = tmp_path / "offer"
    path.write_text(
        json.dumps(dict(at=time.time() - age, node=node, credits=credits, jobs=[], cards=1))
    )
    with pytest.raises(ValueError):
        offers.read_offer(path, "one")


def test_scheduler_idle_and_active_credits(tmp_path, monkeypatch):
    dev = Device(0, "GPU-test", "fixture", 24000)
    layout = SimpleNamespace(
        host=HostCapacity(64, 128, 8), inventory=SimpleNamespace(devices=[dev]), workers=range(64)
    )
    monkeypatch.setenv("GSPLAT_AGENT_NODE", "one")
    monkeypatch.setattr(
        offers, "HostMeter", lambda *args: SimpleNamespace(read=lambda time: (12, 100))
    )
    monkeypatch.setattr(offers.shutil, "disk_usage", lambda path: SimpleNamespace(free=200 * 2**30))
    provider = offers.Offers(tmp_path / "offer", layout, tmp_path)

    def get():
        return offers.read_offer(provider.path, "one")["credits"]

    for drain, busy, expected in [(True, False, 0), (False, True, 0), (False, False, 1)]:
        provider.idle(
            lambda ids, query, busy=busy: (
                ([["GPU-test"]] if busy else [])
                if "compute-apps" in query
                else [["0", "GPU-test", "23500", "0"]]
            ),
            drain,
        )
        assert get() == expected
    plan = SimpleNamespace(node=SimpleNamespace(gpu_budgets={0: DeviceBudget(dev)}))

    def check(expected, cores=30, ram=96, waiting=None, **overrides):
        card = dict(
            blocked=False,
            fault=None,
            sampled_at=time.monotonic(),
            observed={},
            total=24000,
            free=22000,
            admission_sm=10,
        )
        provider.active(
            {"0": {**card, **overrides}},
            {"abc": 1},
            {},
            waiting or {},
            {},
            dict(ready=True, free=cores),
            dict(free_gib=ram),
            False,
            plan,
        )
        assert get() == expected

    check(1)
    check(0, free=123)
    check(0, cores=0)
    check(0, ram=4)
    check(0, blocked=True)
    check(0, fault="stale")
    check(0, admission_sm=100)
    check(0, waiting={1: dict(role="prepare")})
    monkeypatch.setattr(offers.shutil, "disk_usage", lambda path: SimpleNamespace(free=101 * 2**30))
    check(0)
