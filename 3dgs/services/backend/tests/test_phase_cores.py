"""Regression checks for M3 admission and worker-only sampling."""

import pytest

from gsplat_service.phase_scheduling.cores import CORE_COST, WorkerMeter, core_budget
from gsplat_service.phase_scheduling.node import Board, NodeScheduler
from gsplat_service.phase_scheduling.policy import PROFILES

IDS = [0, 1, 2, 3]


def admit(plan, now=20, busy=0, ram=250, cards=None):
    return plan.next_grant(now, cards or {}, cpu_busy=busy, available_gib=ram, cpu_sample_at=now)


def test_roles_and_headroom():
    assert set(CORE_COST) == set(PROFILES) | {"cpu", "prepare", "cpu_retrieval", "cpu_verification"}
    with pytest.raises(ValueError):
        NodeScheduler("M3", IDS, workers=40)
    plan = NodeScheduler("M3", IDS, workers=140)
    for i in range(30):
        plan.submit(str(i), ["cpu_retrieval"])
    for _ in range(25):
        assert admit(plan).gpu is None
    assert admit(plan) is None
    assert plan.budget.free == 1
    assert plan.budget.ceiling == 126


def test_different_costs_atomic_reservations_and_release():
    plan = NodeScheduler("M3", IDS, workers=140)
    for name in "abcd":
        plan.submit(name, ["cpu_verification"])
    plan.submit("short", ["cpu_retrieval"])
    heavy = admit(plan, busy=50)
    assert heavy.job == "a"
    assert admit(plan, busy=50).job == "short"
    assert admit(plan, busy=50) is None
    assert admit(plan, now=24, busy=50).job == "b"
    assert admit(plan, now=24, busy=50) is None
    assert plan.cancel("b") is not None
    assert admit(plan, now=24, busy=50) is None
    plan.finish(heavy.ticket, success=True)
    assert admit(plan, now=25, busy=0).job == "c"


def test_charges_converge_and_bad_samples_stop_dispatch():
    assert core_budget(140, 10, 10, 50, 210, [("cpu", 2)]).free == 56
    assert core_budget(140, 10, 10, 20, 210, [("cpu", 2)]).free == 86
    assert core_budget(140, 10, 10, 0, 90, []).free == 63
    assert core_budget(50, 10, 10, 0, 90, []).fits("cpu")
    for busy, at, ram in (
        (91, 10, 0),
        (None, 10, 128),
        (0, 6, 200),
        (0, None, 200),
        (0, 11, 200),
        (float("nan"), 10, 200),
        (0, 10, float("nan")),
        (101, 10, 130),
    ):
        assert core_budget(140, 10, at, busy, ram, []) is None


def test_m3_keeps_device_policy_and_skips_non_fitting_phases():
    plan = NodeScheduler("M3", IDS, workers=140)
    plan.submit("first", ["final_ba"])
    plan.submit("next", ["main_mapping_ba"])
    boards = {3: Board(24564, 20000, 20, [(19, 10), (20, 10)], True)}
    assert admit(plan, busy=99, cards=boards) is None
    assert admit(plan, busy=80) is None
    g = admit(plan, busy=80, cards=boards)
    assert (g.job, g.gpu, g.borrowed) == ("next", 3, False)
    assert admit(plan, cards=boards) is None
    with pytest.raises(ValueError):
        NodeScheduler("M2", IDS).submit("other", ["cpu_retrieval"])


def test_meter_uses_worker_set_and_ignores_guest_ticks(tmp_path):
    path = tmp_path / "stat"
    meter = WorkerMeter([1, 3])

    def read(n):
        path.write_text(
            f"cpu 0 0 0 0\ncpu0 {n * 5} 0 0 0 0 0 0 0\n"
            f"cpu1 {n} 0 0 0 0 0 0 0 99\ncpu3 0 0 0 {n} 0 0 0 0\nintr 1\n"
        )
        return meter.read(path)

    assert read(1) is None
    assert read(2) == 50
    assert read(2) is None
    path.write_text("cpu1 0 0 0 0 0 0 0 0\n")
    with pytest.raises(ValueError):
        meter.read(path)
