"""Portable no-cache scheduling with synthetic counters, never a CUDA workload."""

from collections import Counter
from dataclasses import replace

import pytest

from gsplat_service.phase_scheduling.cluster import ClusterPlanner, Offer
from gsplat_service.phase_scheduling.controller import PhaseController
from gsplat_service.phase_scheduling.hardware import (
    CPU_STAGES,
    GPU_STAGES,
    VIDEO_STAGES,
    Device,
    Inventory,
)
from gsplat_service.phase_scheduling.host import HostCapacity
from gsplat_service.phase_scheduling.node import Board, NodeScheduler
from gsplat_service.phase_scheduling.preflight import cpu_layout, discover

HOST = HostCapacity(140, 512, 24)


def inventory(*sizes):
    return Inventory(
        tuple(Device(i, f"GPU-{i}", f"model-{size}", size) for i, size in enumerate(sizes)),
        tuple(range(len(sizes))),
    )


def boards(hardware, now=10, sm=0):
    return {
        d.index: Board(
            d.total_mib, d.total_mib - 256, now, [(now - 1, sm), (now, sm)], True, uuid=d.uuid
        )
        for d in hardware.devices
    }


def pick(plan, cards, now=10, busy=0, ram=400):
    return plan.next_grant(now, cards, cpu_busy=busy, cpu_sample_at=now, available_gib=ram)


def test_cluster_places_one_attempt_and_only_its_host_dispatches_the_video():
    cluster = ClusterPlanner()
    assert cluster.accept("video", "digest")
    specs = {"one": inventory(24564), "two": inventory(24564, 24564)}
    hosts = {name: PhaseController(HOST, spec) for name, spec in specs.items()}
    offers = [
        Offer(name, 0, True, 1, wait, 80, 2) for name, wait in zip(hosts, [30, 0], strict=True)
    ]
    attempt = cluster.assign("video", offers, 0)
    assert attempt.node == "two"
    control = hosts[attempt.node]
    name = f"{attempt.job}:{attempt.generation}"
    control.start(name)
    used = set()
    for i, role in enumerate(VIDEO_STAGES):
        now = 6 * (i + 1)
        assert cluster.renew(attempt, now)
        if i:
            control.request(name, role)
        snapshot = boards(specs[attempt.node], now)
        if i % 2:
            snapshot.pop(0)
        grant = control.pick(now, snapshot, cpu_busy=0, cpu_sample_at=now, available_gib=400)
        assert (grant.job, grant.role) == (name, role)
        if role in GPU_STAGES:
            used.add(grant.gpu)
        else:
            assert control.binding(grant) == ""
        control.release(grant, success=True)
    assert used == {0, 1}
    assert not hosts["one"].live and not hosts["one"].ready
    assert control.plan.status(name) == "completed"
    assert cluster.commit(attempt, now)
    assert not cluster.commit(attempt, now)


@pytest.mark.parametrize("size", [1, 2, 4, 6, 8])
@pytest.mark.parametrize("host", [HostCapacity(2.5, 16, 2), HostCapacity(16, 64, 8), HOST])
def test_mixed_nodes_drain_all_queues(size, host):
    spec = inventory(*([12288, 24564, 40960, 81920] * 2)[:size])
    control = PhaseController(host, spec)
    jobs = [f"input-{i}" for i in range(8 * size)]
    for job in jobs:
        control.start(job)
    seen, used = Counter(), set()
    for tick in range(len(jobs) * 15 + 1):
        now = 10.0 + 6 * tick
        cards = boards(spec, now)
        wave = []
        while g := control.pick(
            now, cards, cpu_busy=0, cpu_sample_at=now, available_gib=host.ram_gib
        ):
            assert g.role == VIDEO_STAGES[seen[g.job]]
            seen[g.job] += 1
            if g.role in CPU_STAGES:
                assert g.gpu is None and control.binding(g) == ""
            else:
                assert g.gpu in cards and control.binding(g) == cards[g.gpu].uuid
                used.add(g.gpu)
            wave.append(g)
        assert wave
        for g in wave:
            control.release(g, success=True)
            if seen[g.job] < 15:
                control.request(g.job, VIDEO_STAGES[seen[g.job]])
        if not control.ready:
            break
    assert len(CPU_STAGES) == 3 and len(GPU_STAGES) == 12
    assert seen == {job: 15 for job in jobs}
    assert all(control.plan.status(job) == "completed" for job in jobs)
    if host == HOST:
        assert used == set(spec.ids)


@pytest.mark.parametrize("size", [3, 5, 7, 9, 16])
def test_reject_other_pool_sizes_before_discovery(size, monkeypatch):
    def unexpected_probe(*args, **kwargs):
        pytest.fail("Invalid pool must not query any devices")

    monkeypatch.setattr("subprocess.check_output", unexpected_probe)
    with pytest.raises(ValueError, match="configured GPU count"):
        inventory(*([24564] * size))
    with pytest.raises(ValueError, match="configured GPU count"):
        discover(list(range(size)), tuple(range(size)))


@pytest.mark.parametrize("size", [1, 2, 4, 6, 8])
def test_temporary_loss_does_not_resize_configured_pool(size):
    spec = inventory(*([24564] * size))
    plan = NodeScheduler.unified(HOST, spec)
    plan.submit("first", ["training"])
    plan.submit("next", ["training"])
    cards = boards(spec)
    first = pick(plan, {idx: card for idx, card in cards.items() if idx != 0})
    if size == 1:
        assert first is None
    else:
        assert first.gpu != 0
        plan.finish(first.ticket, success=True)
    assert plan.devices == spec.ids
    assert pick(plan, {0: cards[0]}).gpu == 0


@pytest.mark.parametrize("size", [1, 2, 4, 6, 8])
def test_heavy_ceiling_is_not_a_guaranteed_slot_count(size):
    spec = inventory(*([24564] * size))

    def grants(continuations):
        plan = NodeScheduler.unified(HostCapacity(1024, 2048, 24), spec)
        for role, per_gpu in (
            ("training", 5),
            ("continuation_mapper", continuations),
            ("main_mapping_ba", 2),
        ):
            for i in range(size * per_gpu):
                plan.submit(f"{role}-{i}", [role])
        for tick in range(10 * size):
            now = 10 + tick * 6
            if pick(plan, boards(spec, now), now) is None:
                return tick
        pytest.fail("Heavy limit not enforced")

    assert grants(1) == 7 * size
    # Four trainings and two continuations leave too little VRAM for another BA.
    assert grants(2) == 6 * size


def test_default_allowlist_precedes_probe(monkeypatch):
    def fake(args, **kwargs):
        assert args[2] == "7,2"
        return "2, GPU-a, model A, 24564\n7, GPU-b, model B, 40960\n"

    monkeypatch.setattr("subprocess.check_output", fake)
    with pytest.raises(ValueError, match="allowlist"):
        discover([4])
    assert discover([7, 2], (2, 7)).ids == (7, 2)
    for ids in ([], [False], [2, 2], [-1]):
        with pytest.raises(ValueError):
            discover(ids)
    a = Device(0, "GPU-aa", "gpu", 24564)
    with pytest.raises(ValueError, match="UUID"):
        Inventory((a, replace(a, index=1)))


def test_mixed_identity_and_capabilities():
    spec = inventory(8192, 24564)
    plan = NodeScheduler.unified(HOST, spec)
    plan.submit("work", ["final_ba"])
    cards = boards(spec)
    for change in (
        dict(uuid="GPU-other"),
        dict(total_mib=65536),
        dict(free_mib=8600),
        dict(eligible=False),
        dict(samples=[(10, 1)]),
        dict(sampled_at=5),
    ):
        assert pick(plan, {**cards, 1: replace(cards[1], **change)}) is None
    assert pick(plan, cards).gpu == 1
    with pytest.raises(ValueError, match="final_ba"):
        NodeScheduler.unified(HOST, inventory(8192)).submit_video("too-small")
    card = replace(spec.devices[1], phases=GPU_STAGES - {"training"})
    with pytest.raises(ValueError, match="training"):
        NodeScheduler.unified(HOST, Inventory((card,))).submit_video("unsupported")


def test_mixed_cards_use_standard_sm_even_when_only_smaller_card_is_available():
    spec = inventory(16384, 24564)
    plan = NodeScheduler.unified(HOST, spec)
    plan.submit("map", ["main_feature_matching"])
    cards = boards(spec, sm=50)
    assert pick(plan, {0: cards[0]}).gpu == 0


@pytest.mark.parametrize("mib", [16384, 22527, 22528, 24564])
@pytest.mark.parametrize("role", sorted(GPU_STAGES))
def test_all_devices_use_standard_sm_boundary(role, mib):
    from gsplat_service.phase_scheduling.policy import PROFILES

    limit = PROFILES[role].d7_ceiling
    for size in (1, 2, 4, 6, 8):
        spec = inventory(*([mib] * size))
        plan = NodeScheduler.unified(HOST, spec)
        plan.submit("work", [role])
        assert pick(plan, boards(spec, sm=limit + 0.1)) is None
        assert pick(plan, boards(spec, sm=limit)).role == role


@pytest.mark.parametrize("mib", [16384, 24564])
def test_single_gpu_uses_p90_instead_of_legacy_peak(mib):
    spec = inventory(mib)
    plan = NodeScheduler.unified(HOST, spec)
    plan.submit("train", ["training"])
    # P90 is 64%, while the maximum is 80%.
    card = replace(boards(spec)[0], samples=[(8, 0), (9, 0), (10, 80)])
    assert pick(plan, {0: card}).role == "training"


def test_small_card_uses_standard_limits_but_still_checks_vram():
    spec = inventory(16384)
    plan = NodeScheduler.unified(HOST, spec)
    for i in range(4):
        plan.submit(f"train-{i}", ["training"])
    for now in (10, 16, 22):
        assert pick(plan, boards(spec, now), now).role == "training"
    # Three 4096 MiB reservations leave no room for a fourth plus the guard.
    assert pick(plan, boards(spec, 28), 28) is None
    for i, now in enumerate((28, 34)):
        plan.submit(f"map-{i}", ["main_mapping_ba"])
        assert pick(plan, boards(spec, now), now).role == "main_mapping_ba"


def test_single_gpu_heavy_limits_with_spare_memory():
    spec = inventory(81920)
    plan = NodeScheduler.unified(HOST, spec)
    for role in ("training", "continuation_mapper", "main_mapping_ba"):
        for i in range(5):
            plan.submit(f"{role}-{i}", [role])
    expected = ["training"] * 4 + ["continuation_mapper"] * 2 + ["main_mapping_ba"]
    for i, role in enumerate(expected):
        now = 10 + 6 * i
        assert pick(plan, boards(spec, now), now).role == role
    assert pick(plan, boards(spec, 52), 52) is None


def test_attribution_uses_only_current_device_and_ticket():
    spec = inventory(24564, 24564)
    plan = NodeScheduler.unified(HOST, spec)
    plan.submit("train", ["training"])
    first = pick(plan, boards(spec))
    assert first.gpu == 0
    cards = boards(spec, 17)
    for change in (dict(uuid="GPU-other", free_mib=12000), dict(free_mib=24000)):
        card = replace(cards[0], observed_mib={first.ticket: 10000}, **change)
        assert pick(plan, {0: card}, 17) is None
        assert plan.gpu_budgets[0].mib["training"] == 4096
    card = replace(cards[0], free_mib=12000, observed_mib={first.ticket: 10000})
    pick(plan, {0: card}, 17)
    assert plan.gpu_budgets[0].mib["training"] == 11000
    assert plan.gpu_budgets[1].mib["training"] == 4096
    plan.submit("second", ["training"])
    # 12,000 free minus 1,000 pending is not enough for the learned floor plus guard.
    assert pick(plan, {0: card}, 17) is None
    assert pick(plan, cards, 17).gpu == 1


def test_later_priority_and_light_cpu_backfill_without_a_gpu():
    plan = NodeScheduler.unified(HOST, inventory(24564))
    for name in ("prepare", "cpu_retrieval", "cpu_verification"):
        plan.submit(name, [name])
    assert pick(plan, {}, ram=5) is None
    assert pick(plan, {}, busy=70).role == "cpu_retrieval"
    assert pick(plan, {}, busy=70) is None
    assert pick(plan, {}).role == "cpu_verification"
    assert pick(plan, {}).role == "prepare"


def test_no_early_lease_and_no_stale_release():
    spec = inventory(24564)
    controller = PhaseController(HOST, spec)
    controller.start("attempt")

    def take():
        return controller.pick(10, boards(spec), cpu_sample_at=10, cpu_busy=10, available_gib=400)

    prep = take()
    with pytest.raises(ValueError):
        controller.request("attempt", "native_sift_extraction")
    controller.release(prep, success=True)
    assert take() is None
    with pytest.raises(ValueError):
        controller.request("attempt", "training")
    controller.request("attempt", "native_sift_extraction")
    sift = take()
    assert controller.cancel("attempt") == sift
    with pytest.raises(ValueError):
        controller.release(prep, success=True)
    with pytest.raises(ValueError):
        controller.plan.forget("attempt")
    controller.release(sift, success=True)
    assert controller.plan.status("attempt") == "cancelled"
    controller.plan.forget("attempt")


@pytest.mark.parametrize(
    "stages",
    [
        ["cpu"],
        ["recapture_cache"],
        ["training", "training"],
        ["final_ba", "cpu_retrieval"],
    ],
)
def test_reject_ambiguous_or_invalid_plan(stages):
    with pytest.raises(ValueError):
        NodeScheduler.unified(HOST, inventory(24564)).submit("job", stages)


def test_compact_and_asymmetric_cpu_sets(tmp_path):
    for idx, core in enumerate((0, 0, 1, 1, 2)):
        root = tmp_path / f"cpu{idx}/topology"
        root.mkdir(parents=True)
        (root / "physical_package_id").write_text("0")
        (root / "core_id").write_text(str(core))
    layout = cpu_layout(set(range(5)), tmp_path, compact=True)
    assert layout.monitors == (4,) and layout.workers == (0, 1, 2, 3)
    assert layout.threads == 2
    with pytest.raises(ValueError, match="monitoring"):
        cpu_layout({0, 1}, tmp_path, compact=True)


def test_capacity_shared_once_even_with_eight_cards():
    spec = inventory(*([24564] * 8))
    plan = NodeScheduler.unified(HOST, spec)
    for i in range(8):
        plan.submit(str(i), ["cpu_verification"])
    assert pick(plan, {}).gpu is None
    assert pick(plan, {}).gpu is None
    assert pick(plan, {}) is None
    assert plan.budget.reserved == 88
    assert plan.next_grant(20, {}, cpu_busy=0, available_gib=400, cpu_sample_at=16) is None


def test_mixed_node_stage_handoff_and_foreign_exclusion():
    spec = inventory(16384, 40960)
    plan = NodeScheduler.unified(HOST, spec)
    plan.submit("test", ["main_feature_matching", "cpu_retrieval", "final_ba"])
    cards = boards(spec)
    first = pick(plan, {**cards, 1: replace(cards[1], eligible=False)})
    assert first.gpu == 0
    plan.finish(first.ticket, success=True)
    search = pick(plan, {})
    assert search.gpu is None
    plan.finish(search.ticket, success=True)
    assert pick(plan, cards).gpu == 1
