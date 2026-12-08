from concurrent.futures import ThreadPoolExecutor

import pytest

from gsplat_service.stage4_scheduler import SchedulerStore, StageSpec


@pytest.fixture
def store(tmp_path):
    return SchedulerStore(
        tmp_path / "scheduler.db",
        {
            "worldmirror": ("4", "5"),
            "sfm": ("4", "5"),
            "gsplat": ("0", "1", "2", "3"),
            "render": tuple(str(n) for n in range(6)),
        },
    )


def finish(store, claim, **kwargs):
    return store.finish(
        claim["job_id"],
        claim["stage"],
        claim["token"],
        process_exited=True,
        output_manifest={"verified": True},
        **kwargs,
    )


def test_oldest_ready_job_before_younger_later_stage(store):
    store.submit("old", [StageSpec("render", "render", 1)])
    store.submit("young", [StageSpec("train", "gsplat", 4)])
    first = store.claim()
    assert first["job_id"] == "old"
    assert store.claim() is None  # render holds GPU0, cannot take partial gang.
    finish(store, first)
    assert store.claim()["job_id"] == "young"


def test_blocked_old_gang_prevents_younger_conflicting_backfill(store):
    store.submit("old", [StageSpec("train", "gsplat", 4)])
    store.submit("young", [StageSpec("render", "render", 1)])
    claim = store.claim(unavailable={"0"})
    assert claim["job_id"] == "young" and claim["gpus"] == ["4"]
    assert {r["gpu"] for r in store.snapshot()["leases"]} == {"4"}


def test_parallel_dag_and_fifo_training(store):
    store.submit("a")
    store.submit("b")
    prep_a, prep_b = store.claim(), store.claim()
    assert prep_a["stage"] == prep_b["stage"] == "prepare"
    finish(store, prep_a)
    wm = store.claim()
    assert wm["stage"] == "worldmirror"
    assert store.claim() is None  # shared upstream pair, no hidden GPU6/7
    finish(store, wm)
    features = store.claim()
    assert features["stage"] == "features"
    finish(store, features)
    assert store.claim()["stage"] == "matching"


def test_duplicate_submit_and_atomic_concurrent_claims(store):
    seq = store.submit("a", [StageSpec("wm", "worldmirror", 2)])
    assert store.submit("a", [StageSpec("wm", "worldmirror", 2)]) == seq
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.claim(), range(16)))
    assert len([r for r in results if r]) == 1
    assert len(store.snapshot()["leases"]) == 2


def test_sfm_can_use_one_free_card_but_wm_and_training_cannot(store):
    store.submit("a", [StageSpec("features", "sfm", 2, min_gpu_count=1)])
    claim = store.claim(unavailable={"4"})
    assert claim["gpus"] == ["5"]
    store.submit("b", [StageSpec("wm", "worldmirror", 2)])
    assert store.claim(unavailable={"4"}) is None


def test_waiting_wm_allows_own_features_but_not_younger_job_to_backfill(store):
    store.submit("old", [
        StageSpec("wm", "worldmirror", 2),
        StageSpec("features", "sfm", 2, min_gpu_count=1),
    ])
    store.submit("young", [StageSpec("features", "sfm", 2, min_gpu_count=1)])
    own_features = store.claim(unavailable={"4"})
    assert own_features["job_id"] == "old" and own_features["stage"] == "features"
    assert own_features["gpus"] == ["5"]
    finish(store, own_features)
    # A younger job cannot overwrite the old WM's gang reservation and sneak in.
    assert store.claim(unavailable={"4"}) is None
    wm = store.claim()
    assert wm["job_id"] == "old" and wm["stage"] == "wm"
    assert wm["gpus"] == ["4", "5"]
    finish(store, wm)
    assert store.claim()["job_id"] == "young"


def test_stale_lease_not_reused_until_verified_exit_and_fences_retries(store):
    store.submit("a", [StageSpec("wm", "worldmirror", 2)])
    first = store.claim()
    assert store.mark_stale(float("inf")) == 1
    assert len(store.snapshot()["leases"]) == 2
    with pytest.raises(ValueError):
        store.finish("a", "wm", first["token"], process_exited=False)
    finish(store, first, error="worker died")
    assert store.retry("a", "wm")
    second = store.claim()
    assert second["sequence"] == first["sequence"]
    assert second["attempt"] == 2 and second["token"] != first["token"]
    assert not finish(store, first)
    assert len(store.snapshot()["leases"]) == 2
    assert finish(store, second)


def test_cancel_keeps_running_lease_until_exit_and_blocks_success(store):
    store.submit("a")
    prepare = store.claim()
    finish(store, prepare)
    wm = store.claim()
    store.cancel("a")
    assert store.claim() is None
    assert len(store.snapshot()["leases"]) == 2
    finish(store, wm)
    assert not store.snapshot()["leases"]
    assert {s["status"] for s in store.snapshot()["stages"]} == {"completed", "cancelled"}


def test_reopen_recovers_state_and_rejects_invalid_dag(store):
    store.submit("a", [StageSpec("wm", "worldmirror", 2)])
    lease = store.claim()
    again = SchedulerStore(store.path, store.pools)
    assert again.claim() is None
    assert again.snapshot()["leases"] == store.snapshot()["leases"]
    with pytest.raises(ValueError):
        again.submit("bad", [StageSpec("wm", "worldmirror", 2, ("missing",))])
    finish(again, lease)


def test_owner_authorized_gpu6_and_gpu7_respect_current_availability(store):
    store.pools["sfm"] = ("6", "7")
    store.submit("a", [StageSpec("features", "sfm", 2, min_gpu_count=1)])
    assert store.claim(unavailable={"6", "7"}) is None
    assert store.claim(unavailable={"6"})["gpus"] == ["7"]
