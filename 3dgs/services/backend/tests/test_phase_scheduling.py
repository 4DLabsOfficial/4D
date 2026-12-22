"""Reference tests for the 600/250 phase policy, with no CUDA or service access."""

from dataclasses import replace

import pytest

from gsplat_service.phase_scheduling.node import Board, NodeScheduler
from gsplat_service.phase_scheduling.policy import (
    PROFILES,
    Load,
    admission_sm,
    capacity,
    host_target,
)


def board(now=10, sm=0, **changes):
    reading = Board(24564, 24080, now, [(now - 1, sm), (now, sm)], True)
    return replace(reading, **changes)


def grant(plan, cards, now=10, ram=200, cpu=0):
    return plan.next_grant(now, cards, cpu_busy=cpu, available_gib=ram)


# Independent expectations: VRAM floor, five-second reservation and C3/D7 SM ceilings.
EXPECTED = [
    ("caspar_capability_probe", 2048, 35, 80, 80),
    ("native_sift_extraction", 2048, 46, 55, 55),
    ("feature_matching", 8192, 100, 50, 50),
    ("main_feature_matching", 4096, 98, 40, 55),
    ("main_match_rescue", 14848, 100, 40, 40),
    ("main_mapping_ba", 1536, 97, 45, 60),
    ("superpoint_extraction", 2304, 65, 60, 65),
    ("neural_feature_matching", 3584, 60, 60, 70),
    ("known_pose_seed", 4096, 70, 60, 60),
    ("continuation_mapper", 3072, 80, 50, 65),
    ("final_triangulation", 2304, 65, 70, 70),
    ("final_ba", 8192, 100, 50, 50),
    ("training", 4096, 92, 60, 70),
    ("recapture_anchor_matching", 5632, 100, 70, 70),
    ("recapture_cache", 8192, 100, 70, 70),
    ("preview_export", 2048, 22, 85, 85),
    ("sog_conversion", 2048, 100, 50, 65),
]


@pytest.mark.parametrize("role,mib,reserve,c3,d7", EXPECTED)
def test_profile_boundaries(role, mib, reserve, c3, d7):
    assert list(PROFILES) == [r[0] for r in EXPECTED]
    for single, ceiling in [(True, c3), (False, d7)]:
        assert capacity(24564, mib, ceiling, []).fits(role, single=single)
        assert not capacity(24564, mib - 1, 0, []).fits(role, single=single)
        assert not capacity(24564, mib, ceiling + 0.1, []).fits(role, single=single)
    assert capacity(24564, 20000, 0, [Load(role, 4.99)]).busy_pct == reserve
    assert capacity(24564, 20000, 0, [Load(role, 5)]).busy_pct == 0


def test_no_double_billing_or_unverified_memory_credit():
    assert capacity(24564, 20000, 0, [Load("training", 6, 3000)]).free_mib == 18904
    assert capacity(24564, 24080, 0, [Load("training", 6, 3000)]).free_mib == 19984
    assert capacity(24564, 20000, None, []) is None


def test_sm_filter():
    samples = [(1, 10), (2, 100), (3, 20)]
    assert admission_sm(samples, 3, single=True) == 100
    assert admission_sm(samples, 3, single=False) == pytest.approx(84)
    assert admission_sm(samples, 6.01, single=False) is None
    assert admission_sm([*samples, (4, None), (5, 0)], 5, single=True) is None
    assert admission_sm([(1, 0), (5, 0)], 5, single=True) is None


@pytest.mark.parametrize("mode,train_limit,total", [("C3", 2, 4), ("D7", 4, 7)])
def test_heavy_slots(mode, train_limit, total):
    single = mode == "C3"

    def fits(roles, role):
        return capacity(24564, 24080, 0, [Load(r, 10) for r in roles]).fits(role, single=single)

    assert fits(["training"] * (train_limit - 1), "training")
    assert not fits(["training"] * train_limit, "training")
    for role in ["main_mapping_ba", "continuation_mapper"]:
        assert not fits([role] * 2, role)
    heavy = ["main_mapping_ba"] * 2 + ["continuation_mapper"] * 2 + ["training"] * (total - 4)
    assert not fits(heavy, "training")
    assert fits(heavy[1:], "training")


@pytest.mark.parametrize("mode,devices", [("C3", [1]), ("D7", [1, 2]), ("M2", [0, 1, 2, 3])])
def test_cache_stages_excluded_before_grants(mode, devices):
    stages = ["final_ba", "recapture_anchor_matching", "recapture_cache", "training"]
    plan = NodeScheduler(mode, devices)
    cards = {device: board() for device in devices}
    plan.submit("normal", stages)
    for role in ["final_ba", "training"]:
        next_stage = grant(plan, cards)
        assert next_stage.role == role
        plan.finish(next_stage.ticket, success=True)
    assert plan.status("normal") == "completed"
    with pytest.raises(ValueError, match="nonempty"):
        plan.submit("cache-only", stages[1:3])
    plan.submit("legacy", stages, build_recapture_cache=True)
    for role in stages:
        next_stage = grant(plan, cards)
        assert next_stage.role == role
        plan.finish(next_stage.ticket, success=True)


def test_priority_fallback_and_fifo():
    scheduler = NodeScheduler("C3", [1])
    scheduler.submit("a", ["native_sift_extraction"])
    scheduler.submit("b", ["training"])
    scheduler.submit("c", ["training"])
    scheduler.submit("d", ["sog_conversion"])
    # SOG is not feasible with 55% SM activity. Try the next queue.
    boards = {1: board(sm=55)}
    first = grant(scheduler, boards)
    assert first.job == "b"
    assert grant(scheduler, boards) is None
    scheduler.finish(first.ticket, success=True)
    assert grant(scheduler, boards).job == "c"


@pytest.mark.parametrize(
    "gpu",
    [
        board(eligible=False),
        board(now=6),
        board(sm=float("nan")),
        board(samples=[]),
        board(free_mib=-1),
    ],
)
def test_bad_board_never_selected(gpu):
    scheduler = NodeScheduler("C3", [1])
    scheduler.submit("a", ["training"])
    assert grant(scheduler, {1: gpu, 2: board()}) is None


def test_permitted_devices_only():
    for mode, ids in [("D7", [1, 1]), ("C3", [4]), ("M1", [1, 2]), ("other", [0])]:
        with pytest.raises(ValueError):
            NodeScheduler(mode, ids)


def test_dependency_release_and_cross_card_handoff():
    scheduler = NodeScheduler("D7", [1, 2])
    scheduler.submit("a", ["prepare", "main_mapping_ba", "cpu", "training"])
    prep = grant(scheduler, {})
    assert prep.gpu is None and grant(scheduler, {}) is None
    scheduler.finish(prep.ticket, success=True)
    first = grant(scheduler, {1: board()})
    assert first.gpu == 1
    assert grant(scheduler, {2: board()}) is None
    scheduler.finish(first.ticket, success=True)
    cpu = grant(scheduler, {})
    assert cpu.gpu is None
    scheduler.finish(cpu.ticket, success=True)
    last = grant(scheduler, {2: board()})
    assert last.gpu == 2
    with pytest.raises(KeyError):
        scheduler.finish(first.ticket, success=True)
    scheduler.finish(last.ticket, success=True)
    assert scheduler.status("a") == "completed"


def test_cancel_waits_for_exit_and_failure_stops_sequence():
    scheduler = NodeScheduler("C3", [0])
    for name in "abc":
        scheduler.submit(name, ["training", "sog_conversion"])
    a = grant(scheduler, {0: board()})
    scheduler.cancel("c")
    assert scheduler.cancel("a") == a
    assert grant(scheduler, {0: board()}) is None
    scheduler.finish(a.ticket, success=True)
    b = grant(scheduler, {0: board()})
    scheduler.finish(b.ticket, success=False)
    assert grant(scheduler, {0: board()}) is None
    assert [scheduler.status(n) for n in "abc"] == ["cancelled", "failed", "cancelled"]


def test_d7_contention_penalty():
    s = NodeScheduler("D7", [1, 2])
    for name in "ab":
        s.submit(name, ["training"])
    assert grant(s, {1: board()}).gpu == 1
    assert grant(s, {1: board(16), 2: board(16, sm=10)}, 16).gpu == 2


@pytest.mark.parametrize("mode,expected", [("M0", None), ("M1", 3), ("M2", 3)])
def test_only_alternate_pair_available(mode, expected):
    s = NodeScheduler(mode, [0, 1, 2, 3])
    s.submit("x", ["training"], home=None if mode == "M2" else 0)
    choice = grant(s, {3: board()})
    assert (choice.gpu if choice else None) == expected
    if choice:
        assert choice.borrowed == (mode == "M1")


def test_pair_first_then_borrow():
    s = NodeScheduler("M1", [0, 1, 2, 3])
    s.submit("a", ["training"], home=0)
    s.submit("b", ["native_sift_extraction"], home=1)
    assert grant(s, {2: board()}).job == "b"
    borrowed = grant(s, {3: board()})
    assert borrowed.job == "a" and borrowed.borrowed


def test_preparation_and_host_budget_shared_between_pairs():
    s = NodeScheduler("M1", [0, 1, 2, 3])
    for i in range(16):
        s.submit(str(i), ["prepare", "cpu"])
    preparation = [grant(s, {}) for _ in range(8)]
    assert all(x.role == "prepare" for x in preparation)
    assert grant(s, {}) is None
    for phase in preparation:
        s.finish(phase.ticket, success=True)
    for _ in range(8):
        assert grant(s, {}).role == "prepare"
    assert grant(s, {}, ram=60) is None
    assert grant(s, {}, now=11).role == "cpu"
    assert grant(s, {}, now=11) is None
    assert [host_target(x, 200) for x in (None, 55, 60, 70, 80)] == [6, 12, 10, 8, 6]
    assert host_target(0, 80) == 6
