"""Offline admission checks against recorded 4090-pressure/1.1.0 snapshots.

No GPU access, no live processes, no throughput estimates. Each snapshot is an
independent test of all 15 queues against the measured background load. Prior
leases are intentionally not reconstructed from counter values.
"""

import argparse
import json
from collections import Counter
from pathlib import Path

from gsplat_service.phase_scheduling.hardware import (
    CPU_STAGES,
    VIDEO_STAGES,
    Device,
    Inventory,
)
from gsplat_service.phase_scheduling.host import HostCapacity
from gsplat_service.phase_scheduling.node import Board, NodeScheduler


def replay(root: Path):
    with (root / "events.jsonl").open() as events:
        profile = next(row for row in map(json.loads, events) if row["event"] == "profile")
    host = HostCapacity(**profile["host_capacity"])
    inventory = None
    counts = Counter()
    isolated = Counter()
    samples = 0
    with (root / "resources.jsonl").open() as source:
        for row in map(json.loads, source):
            if row["monitor_version"] != "4090-pressure/1.1.0" or row["sample_errors"]:
                raise ValueError("Expected valid monitor 1.1.0 data")
            if inventory is None:
                devices = tuple(
                    Device(int(i), card["uuid"], "trace", card["total"])
                    for i, card in row["cards"].items()
                )
                inventory = Inventory(devices, tuple(d.index for d in devices))
            samples += 1
            data = row["host"]
            now = max(data["at"], *(c["sampled_at"] for c in row["cards"].values()))
            cards = {
                int(i): Board(
                    c["total"],
                    c["free"],
                    c["sampled_at"],
                    c["samples"],
                    c["fault"] is None,
                    uuid=c["uuid"],
                )
                for i, c in row["cards"].items()
            }
            node = NodeScheduler.unified(host, inventory)
            for role in VIDEO_STAGES:
                node.submit(role, [role])
                control = NodeScheduler.unified(host, inventory)
                control.submit(role, [role])
                if control.next_grant(
                    now,
                    cards,
                    cpu_busy=data["cpu"],
                    cpu_sample_at=data["at"],
                    available_gib=data["free_gib"],
                ):
                    isolated[role] += 1
            reserved = Counter()
            while grant := node.next_grant(
                now,
                cards,
                cpu_busy=data["cpu"],
                cpu_sample_at=data["at"],
                available_gib=data["free_gib"],
            ):
                counts[grant.role] += 1
                if grant.gpu is None:
                    if grant.role not in CPU_STAGES:
                        raise RuntimeError("Missing GPU binding")
                else:
                    gpu = grant.gpu
                    card = cards[gpu]
                    profile = node.gpu_budgets[gpu]
                    reserved[gpu] += profile.mib[grant.role]
                    if (
                        not card.eligible
                        or card.uuid != profile.card.uuid
                        or reserved[gpu] + profile.card.guard_mib > card.free_mib
                    ):
                        raise RuntimeError("Invalid device or memory admission")
    if not samples:
        raise ValueError("No recorded snapshots")
    return {
        "snapshots": samples,
        "all_queues": {role: counts[role] for role in VIDEO_STAGES},
        "one_queue": {role: isolated[role] for role in VIDEO_STAGES},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    print(json.dumps(replay(parser.parse_args().trial)))
