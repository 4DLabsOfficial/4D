"""Host-independent sampler protocol, placement and recovery tests."""

import pytest

from gsplat_service.phase_scheduling.node import Board, NodeScheduler
from gsplat_service.phase_scheduling.preflight import cpu_layout
from gsplat_service.phase_scheduling.telemetry import Counter, StallGuard


def ingest(c, start, end, count=100, value=10, delay=0):
    line = f"SM2 {round(start * 1e9)} {round(end * 1e9)} {count} {value}"
    return c.ingest(line, end + delay)


def test_rate_normalized_with_producer_clock_and_fresh_warmup():
    c = Counter(0)
    assert ingest(c, 0, 1.53, 153, 25) is None
    assert c.snapshot(1.54)["admission_sm"] is None
    assert ingest(c, 1.53, 3.06, 153, 75) is None
    assert c.snapshot(3.1)["admission_sm"] == pytest.approx(70)
    assert c.snapshot(3.1, single=True)["admission_sm"] == 75
    assert ingest(c, 3.06, 4.06, 153) == "rate"
    assert c.snapshot(4.1)["admission_sm"] is None
    assert ingest(c, 4.06, 5.06) is None
    assert c.snapshot(5.1)["admission_sm"] is None
    assert ingest(c, 5.06, 6.06) is None
    assert c.snapshot(6.1)["admission_sm"] == 10
    assert c.snapshot(9.07)["fault"] == "stale"


@pytest.mark.parametrize(
    "line,reason",
    [
        ("SM 100 0", "format"),
        ("SM2 0 0 100 0", "sequence"),
        ("SM2 0 1000000000 100 nan", "value"),
        ("SM2 0 1000000000 100 101", "value"),
        ("SM2 0 1000000000 0 0", "rate"),
        ("SM2 0 1000000000 74 0", "rate"),
        ("SM2 0 440000000 44 0", "window"),
        ("SM2 0 2600000000 260 0", "window"),
        ("SM2 0 4000000000 400 0", "clock"),
        ("abc 0 1000000000 100 0", "version"),
    ],
)
def test_invalid_input_never_admits(line, reason):
    c = Counter(0)
    assert c.ingest(line, 3) == reason
    assert c.snapshot(3)["admission_sm"] is None


def test_stale_buffer_duplicates_restart_and_eof():
    c = Counter(0)
    assert ingest(c, 0, 1, delay=4) == "clock"
    assert ingest(c, 4, 5) is None
    assert ingest(c, 4, 5) == "sequence"
    assert ingest(c, 5, 6) is None
    assert ingest(c, 7, 8) is None
    assert c.snapshot(8)["admission_sm"] is None
    assert ingest(c, 8, 9) is None
    c.close()
    assert ingest(c, 9, 10) == "eof"
    assert c.snapshot(10)["fault"] == "eof"


def test_failed_card_is_local_and_global_stall_is_bounded():
    guard = StallGuard(180)
    plan = NodeScheduler("M2", [0, 1, 2, 3])
    sensors = [Counter(0) for _ in range(4)]
    for end in range(1, 201):
        for g, c in enumerate(sensors):
            ingest(c, end - 1, end, 153 if g == 3 else 100)
        assert not guard.blocked(end, progress_possible=True)
    plan.submit("a", ["training"])
    boards = {
        g: Board(24564, 24000, 200, c.snapshot(200)["samples"], True) for g, c in enumerate(sensors)
    }
    assert plan.next_grant(200, {3: boards[3]}, cpu_busy=20, available_gib=128) is None
    assert plan.next_grant(200, boards, cpu_busy=20, available_gib=128).gpu != 3
    assert not guard.blocked(201, progress_possible=False)
    assert not guard.blocked(380, progress_possible=False)
    assert not guard.blocked(381, progress_possible=True)
    assert not guard.blocked(382, progress_possible=False)
    assert guard.blocked(562, progress_possible=False)


def test_cpu_affinity_on_non_contiguous_cpuset(tmp_path):
    ids = {8, 9, 10, 11, 40, 41, 42, 43}
    for cpu in ids:
        root = tmp_path / f"cpu{cpu}/topology"
        root.mkdir(parents=True)
        (root / "physical_package_id").write_text("0")
        (root / "core_id").write_text(str(cpu % 32))
    layout = cpu_layout(ids, tmp_path)
    assert layout.monitors == (8, 40)
    assert set(layout.workers) == ids - set(layout.monitors)
    assert layout.preparations == layout.cpu_slots == 1
    with pytest.raises(ValueError):
        cpu_layout({8, 40}, tmp_path)
    s = NodeScheduler("M1", [0, 1, 2, 3], cpu_limit=1)
    for name in ("a", "b"):
        s.submit(name, ["cpu"])
    assert s.next_grant(1, {}, cpu_busy=5, available_gib=200)
    assert not s.next_grant(2, {}, cpu_busy=5, available_gib=200)
