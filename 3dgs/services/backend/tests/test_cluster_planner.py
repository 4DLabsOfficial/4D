"""Cluster planning tests without an external broker, storage or credentials."""

import pytest

from gsplat_service.phase_scheduling.cluster import ClusterPlanner, Offer


def offer(node="west", compute=20, at=0, **kwargs):
    return Offer(node, at, kwargs.pop("eligible", True), 1, 2, compute, 1, **kwargs)


def test_dispatch_deduplication_pending_work_and_heartbeat_accounting():
    planner = ClusterPlanner()
    for job in ["one", "two", "three"]:
        assert planner.accept(job, "same-video")
        assert not planner.accept(job, "same-video")
    with pytest.raises(ValueError, match="Conflicting"):
        planner.accept("one", "other")
    choices = [offer(), offer("east", 25)]
    a = planner.assign("one", choices, 0)
    assert a.node == "west"
    assert planner.assign("one", choices, 1) is None
    assert planner.assign("two", choices, 1).node == "east"
    included = frozenset({("one", 1)})
    assert planner.assign("three", [offer(included=included), offer("south", 24)], 1).node == "west"


def test_no_cache_uses_earliest_finish_then_node_id_even_with_a_stale_cache_hint():
    p = ClusterPlanner()
    p.accept("one", "hash")
    choices = [offer("slow", 42, cache_hit=True), offer("west"), offer("east")]
    assert p.assign("one", choices, 6).node == "east"


def test_pending_estimate_can_change_the_winner_until_reflected_in_the_report():
    p = ClusterPlanner()
    for job in ("existing", "next", "last"):
        assert p.accept(job, "video")
    owner = p.assign("existing", [offer("a", 180)], 0)
    a = Offer("a", 1, True, 20, 90, 620, 30)
    b = Offer("b", 1, True, 40, 120, 660, 30)
    assert p.assign("next", [a, b], 1).node == "b"
    assert p.commit(owner, 2)
    assert p.assign("last", [a, b], 2).node == "a"


def test_offer_with_overflowing_finish_estimate_is_rejected():
    p = ClusterPlanner()
    assert p.accept("one", "hash")
    assert p.assign("one", [Offer("a", 0, True, 1e308, 1e308, 1, 1)], 0) is None


def test_stale_unhealthy_and_invalid_nodes_filtered_before_cache_affinity():
    p = ClusterPlanner(prefer_recapture_cache=True)
    p.accept("one", "hash")
    bad = [
        offer(cache_hit=True),
        offer(at=9, eligible=False),
        offer(at=9, compute=float("nan")),
        offer(at=20),
        offer(at=9, compute=-1),
    ]
    assert p.assign("one", bad, 9) is None
    result = p.assign("one", [*bad, offer("a", at=10), offer("b", 42, at=10, cache_hit=True)], 10)
    assert result.node == "b"


def test_lease_expiry_does_not_implicitly_authorize_takeover():
    p = ClusterPlanner(ttl=10)
    p.accept("one", "hash")
    first = p.assign("one", [offer()], 0)
    assert p.renew(first, 8)
    assert not p.retire(first, 10, fenced=True)
    assert not p.renew(first, 18)
    assert not p.commit(first, 18)
    assert not p.retire(first, 18, fenced=False)
    assert p.assign("one", [offer("b", at=18)], 18) is None
    assert p.retire(first, 18, fenced=True)
    second = p.assign("one", [offer("b", at=18)], 18)
    assert second.node == "b" and second.generation == 2
    assert not p.commit(first, 19)
    assert p.commit(second, 20)
    assert not p.commit(second, 21)
    assert p.cancel("one") is None
    assert p.assign("one", [offer(at=21)], 21) is None


def test_cancellation_before_and_during_processing():
    p = ClusterPlanner()
    assert p.cancel("first") is None
    assert not p.accept("first", "hash")
    p.accept("second", "hash")
    a = p.assign("second", [offer()], 0)
    assert p.cancel("second") == a
    assert not p.renew(a, 1)
    assert not p.commit(a, 2)
    assert p.retire(a, 3, fenced=True)
    assert p.assign("second", [offer()], 4) is None
