"""Exercise all planning layers on synthetic snapshots; never start a reconstruction."""

import json
from collections import Counter

from gsplat_service.phase_scheduling.cluster import ClusterPlanner, Offer
from gsplat_service.phase_scheduling.hardware import U1_COUNTS, VIDEO_STAGES, Device, Inventory
from gsplat_service.phase_scheduling.host import HostCapacity
from gsplat_service.phase_scheduling.node import Board, NodeScheduler

# Dependency order is a property of the input plan, not the admission rank.
STAGES = (
    "prepare",
    "native_sift_extraction",
    "main_feature_matching",
    "main_mapping_ba",
    "superpoint_extraction",
    "neural_feature_matching",
    "known_pose_seed",
    "continuation_mapper",
    "final_triangulation",
    "final_ba",
    "cpu",
    "training",
    "preview_export",
    "sog_conversion",
)


def exercise(mode, devices):
    stages = STAGES
    if mode == "U1":
        sizes = (16384, 24564, 40960, 81920)
        spec = Inventory(
            tuple(Device(i, f"GPU-test-{i}", "simulated", sizes[i % 4]) for i in devices),
            tuple(devices),
        )
        plan = NodeScheduler.unified(HostCapacity(140, 160, 24), spec)
        stages = VIDEO_STAGES
    elif mode == "M4":
        plan = NodeScheduler(mode, devices, host=HostCapacity(140, 160, 24))
        stages = VIDEO_STAGES
    else:
        plan = NodeScheduler(mode, devices, workers=140)
    jobs = [f"input-{i}" for i in range(8 * len(devices))]
    for i, name in enumerate(jobs):
        # The first eight prepared jobs belong to the temporarily unavailable pair.
        home = (i // 8) % 2 if mode in ("M0", "M1") else None
        plan.submit(name, stages, home=home)

    counts = Counter()
    borrowed = 0
    # Model transient unavailability on one pair to exercise cross-pair borrowing.
    for tick in range(len(jobs) * len(stages) + 10):
        now = tick * 10.0
        boards = {
            g: Board(
                sizes[g % 4] if mode == "U1" else 24564,
                sizes[g % 4] - 484 if mode == "U1" else 24080,
                now,
                [(now - 1, 20), (now, 20)],
                eligible=not (len(devices) == 4 and tick < 5 and g in (0, 1)),
                uuid=f"GPU-test-{g}" if mode == "U1" else None,
            )
            for g in devices
        }
        wave = []
        while choice := plan.next_grant(
            now, boards, cpu_busy=45, available_gib=160, cpu_sample_at=now
        ):
            wave.append(choice)
            if choice.gpu is not None:
                counts[choice.gpu] += 1
            borrowed += int(choice.borrowed)
        for grant in wave:
            plan.finish(grant.ticket, success=True)
        if all(plan.status(name) == "completed" for name in jobs):
            return dict(mode=mode, jobs=len(jobs), gpu_grants=dict(counts), borrowed=borrowed)
    raise RuntimeError("Synthetic queue did not drain")


def cluster_example():
    planner = ClusterPlanner()
    forecast = [Offer("node-1", 0, True, 2, 12, 20, 2), Offer("node-2", 0, True, 4, 3, 22, 2)]
    owners = {}
    for job in ("first", "second"):
        planner.accept(job, "sample-digest")
        owner = planner.assign(job, forecast, now=0)
        owners[job] = owner.node
    return owners


if __name__ == "__main__":
    for mode, devices in (
        ("C3", [1]),
        ("D7", [1, 2]),
        ("M0", [0, 1, 2, 3]),
        ("M1", [0, 1, 2, 3]),
        ("M2", [0, 1, 2, 3]),
        ("M3", [0, 1, 2, 3]),
        ("M4", [0, 1, 2, 3]),
        *(("U1", list(range(n))) for n in U1_COUNTS),
    ):
        print(json.dumps(exercise(mode, devices)))
    print(json.dumps({"cluster_assignments": cluster_example()}))
