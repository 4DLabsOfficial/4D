"""M3: weighted CPU admission for a shared four-board node."""

from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

# Initial logical-core estimates from aggregate M2 observations, not hard quotas.
# Unclassified CPU work is charged at the more expensive verification rate.
CORE_COST = {
    "prepare": 10,
    "cpu": 40,
    "cpu_retrieval": 5,
    "cpu_verification": 40,
    "caspar_capability_probe": 2,
    "native_sift_extraction": 7,
    "feature_matching": 20,
    "main_feature_matching": 20,
    "main_match_rescue": 20,
    "main_mapping_ba": 4,
    "superpoint_extraction": 4,
    "neural_feature_matching": 4,
    "known_pose_seed": 3,
    "continuation_mapper": 4,
    "final_triangulation": 3,
    "final_ba": 30,
    "training": 2,
    "recapture_anchor_matching": 12,
    "recapture_cache": 4,
    "preview_export": 4,
    "sog_conversion": 2,
}
HEADROOM = 0.10
WARMUP_SECONDS = 3.0


@dataclass(frozen=True)
class CoreBudget:
    ceiling: float
    measured: float
    reserved: float
    warming: float

    @property
    def free(self) -> float:
        # Do not charge running work twice. Cover bursts not visible to the sampler yet.
        return max(0.0, self.ceiling - max(self.measured + self.warming, self.reserved))

    def fits(self, role: str) -> bool:
        return CORE_COST[role] <= self.free


def core_budget(
    workers: int,
    now: float,
    sampled_at: float | None,
    busy_pct: float | None,
    available_gib: float,
    active: Iterable[tuple[str, float]],
) -> CoreBudget | None:
    if (
        sampled_at is None
        or busy_pct is None
        or not 0 <= busy_pct <= 100
        or not 0 <= now - sampled_at <= 3
        or not isfinite(available_gib)
        or available_gib < 64
    ):
        return None
    ceiling = workers * (1 - HEADROOM)
    if available_gib < 128:
        ceiling = max(max(CORE_COST.values()), ceiling * 0.5)
    reserved = warming = 0
    for role, started in active:
        cost = CORE_COST[role]
        reserved += cost
        if sampled_at - started < WARMUP_SECONDS:
            warming += cost
    return CoreBudget(ceiling, workers * busy_pct / 100, reserved, warming)


class WorkerMeter:
    """Measure all workloads on just the selected logical CPUs using Linux tick deltas."""

    def __init__(self, workers: Iterable[int]):
        self.labels = {f"cpu{i}" for i in workers}
        if not self.labels:
            raise ValueError("No worker CPUs")
        self.previous: dict[str, tuple[int, int]] = {}

    def read(self, path: Path = Path("/proc/stat")) -> float | None:
        ticks = {}
        for line in path.read_text().splitlines():
            if not line.startswith("cpu"):
                break
            label, *fields = line.split()
            if label in self.labels:
                values = [int(s) for s in fields[:8]]
                if len(values) != 8 or min(values) < 0:
                    raise ValueError("Invalid CPU counters")
                ticks[label] = sum(values), sum(values[3:5])
        if ticks.keys() != self.labels:
            raise ValueError("Worker CPU topology changed")
        old, self.previous = self.previous, ticks
        if not old:
            return None
        total = idle = 0
        for label, (count, paused) in ticks.items():
            delta = count - old[label][0]
            rest = paused - old[label][1]
            if delta <= 0 or not 0 <= rest <= delta:
                return None
            total += delta
            idle += rest
        return 100 * (total - idle) / total
