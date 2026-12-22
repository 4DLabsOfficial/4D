"""M4 admission, isolated CPU budgets and cgroup v2 regression cases."""

import pytest

from gsplat_service.phase_scheduling.adaptive import ORDER, adaptive_budget, estimates
from gsplat_service.phase_scheduling.cores import CORE_COST
from gsplat_service.phase_scheduling.host import HostCapacity, HostMeter, detect_capacity
from gsplat_service.phase_scheduling.node import Board, NodeScheduler


def test_parent_quota_and_memory_accounting(tmp_path):
    proc = tmp_path / "proc"
    root = tmp_path / "cg"
    parent = root / "service"
    group = parent / "unit"
    group.mkdir(parents=True)
    (proc / "self").mkdir(parents=True)
    (proc / "self/cgroup").write_text("0::/service/unit")
    (proc / "meminfo").write_text("MemTotal: 67108864 kB\nMemAvailable: 50331648 kB\n")
    (root / "cgroup.controllers").touch()
    (group / "cpu.max").write_text("500000 100000")
    (parent / "cpu.max").write_text("250000 100000")
    (parent / "memory.max").write_text(str(16 << 30))
    (parent / "memory.current").write_text(str(7 << 30))
    (group / "memory.max").write_text("max")
    (group / "cpu.stat").write_text("usage_usec 0")
    host = detect_capacity(8, 8, proc, root)
    assert host == HostCapacity(2.5, 16, 2)
    meter = HostMeter(tuple(range(8)), host, proc, root)

    def read(t, usage):
        (proc / "stat").write_text("".join(f"cpu{i} 0 0 0 {t * 100} 0 0 0 0\n" for i in range(8)))
        (parent / "cpu.stat").write_text(f"usage_usec {usage}")
        return meter.read(t)

    assert read(1, 0) == (None, 9)
    assert read(2, 2_000_000) == (80, 9)
    assert read(3, 1) == (None, 9)
    (parent / "cpu.max").write_text("100000 100000")
    with pytest.raises(ValueError, match="preflight"):
        read(4, 2)
    (proc / "self/cgroup").write_text("0::/../bad")
    with pytest.raises(ValueError):
        detect_capacity(8, 8, proc, root)


@pytest.mark.parametrize("width,ram", [(2.5, 16), (8, 32), (64, 128), (140, 512), (384, 1024)])
def test_every_role_can_fit_a_clean_node(width, ram):
    host = HostCapacity(width, ram, min(int(width), 24))
    assert set(estimates(host)) == set(ORDER) == set(CORE_COST)
    budget = adaptive_budget(host, 10, 10, 0, host.ram_floor, [], {})
    assert all(budget.fits(r) for r in CORE_COST)
    for at, busy, free in [(6, 0, ram), (11, 0, ram), (10, None, ram), (10, 0, host.ram_floor - 1)]:
        assert adaptive_budget(host, 10, at, busy, free, [], {}) is None


def test_credit_only_settled_matching_tickets():
    host = HostCapacity(140, 512, 24)

    def cost(role, start, sample):
        return adaptive_budget(host, 10, 10, 0, 400, [(12, role, start)], sample).reserved

    role = "main_mapping_ba"
    assert cost(role, 3, {12: 1}) == 1.5
    assert cost(role, 8, {12: 1}) == 4
    for invalid in ({12: 0}, {13: 1}, {12: float("nan")}):
        assert cost(role, 3, invalid) == 4
    assert cost("training", 3, {12: 0.1}) == 2
    assert cost("cpu_verification", 3, {12: 1}) == estimates(host)["cpu_verification"]


@pytest.mark.parametrize("devices", [[3], [0, 2], [0, 1, 2, 3]])
def test_preserve_burst_room_and_continue_downstream(devices):
    plan = NodeScheduler("M4", devices, host=HostCapacity(140, 512, 24))
    plan.submit("early", ["prepare"])
    plan.submit("verify", ["cpu_verification"])
    plan.submit("late", ["preview_export"])
    boards = {i: Board(24564, 24000, 10, [(9, 0), (10, 0)], True) for i in [*devices, 4]}

    def take(busy):
        return plan.next_grant(10, boards, cpu_busy=busy, available_gib=400, cpu_sample_at=10)

    stage = take(70)
    assert stage.job == "late" and stage.gpu in devices
    assert take(70) is None
    assert take(50).job == "verify"
    assert take(50) is None
    assert take(0).job == "early"


def test_unavailable_gpu_does_not_drain_cpu():
    host = HostCapacity(24, 32, 12)
    plan = NodeScheduler("M4", [2], host=host)
    plan.submit("early", ["cpu_retrieval"])
    plan.submit("late", ["final_ba"])
    assert plan.next_grant(1, {}, cpu_busy=70, available_gib=20, cpu_sample_at=1).job == "early"
    with pytest.raises(ValueError):
        NodeScheduler("M4", [4], host=host)
    with pytest.raises(ValueError):
        NodeScheduler("M4", [0])
    with pytest.raises(ValueError):
        NodeScheduler("M4", [], host=host)


def test_m4_respects_memory_and_local_preparation_limit():
    host = HostCapacity(24, 32, 12)
    plan = NodeScheduler("M4", [0, 1], host=host)
    for job in ("a", "b"):
        plan.submit(job, ["prepare"])

    def take(i):
        return plan.next_grant(i, {}, cpu_busy=0, available_gib=25, cpu_sample_at=i)

    first = take(1)
    assert plan.cancel(first.job) == first
    assert take(8) is None
    plan.finish(first.ticket, success=True)
    assert take(9).job == "b"


def test_four_board_no_cache_plan_goes_from_final_ba_to_training():
    devices = [0, 1, 2, 3]
    plan = NodeScheduler("M4", devices, host=HostCapacity(140, 512, 24))
    plan.submit("normal", ["final_ba", "recapture_anchor_matching", "recapture_cache", "training"])
    boards = {i: Board(24564, 24000, 10, [(9, 0), (10, 0)], True) for i in devices}
    for role in ["final_ba", "training"]:
        grant = plan.next_grant(10, boards, cpu_busy=0, available_gib=400, cpu_sample_at=10)
        assert grant.role == role
        plan.finish(grant.ticket, success=True)
    assert plan.status("normal") == "completed"


def test_burst_drain_backfills_light_work_only():
    plan = NodeScheduler("M4", [0], host=HostCapacity(140, 512, 24))
    plan.submit("burst", ["cpu_verification"])
    plan.submit("match", ["main_feature_matching"])
    plan.submit("light", ["neural_feature_matching"])
    boards = {0: Board(24564, 24000, 10, [(9, 0), (10, 0)], True)}
    grant = plan.next_grant(10, boards, cpu_busy=70, available_gib=400, cpu_sample_at=10)
    assert grant.job == "light"
    plan.finish(grant.ticket, success=True)
    assert plan.next_grant(10, boards, cpu_busy=70, available_gib=400, cpu_sample_at=10) is None
    assert (
        plan.next_grant(10, boards, cpu_busy=50, available_gib=400, cpu_sample_at=10).job == "burst"
    )
