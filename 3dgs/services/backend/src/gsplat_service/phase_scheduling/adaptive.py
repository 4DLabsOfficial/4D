"""M4: per-host CPU estimates and pipeline-aware admission."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from math import ceil, isfinite

from .cores import CORE_COST, HEADROOM, WARMUP_SECONDS, CoreBudget
from .host import HostCapacity
from .policy import PRIORITY

# Leave room between GPU ranks for CPU-only dependencies.
ORDER = {role: rank * 2 for role, rank in PRIORITY.items()}
# The joint pipeline builds both cache products before it enters training.
ORDER["training"] = ORDER["recapture_cache"] + 1
ORDER.update(
    prepare=0,
    cpu=1,
    cpu_retrieval=ORDER["main_mapping_ba"] + 1,
    cpu_verification=ORDER["neural_feature_matching"] + 1,
)
BURSTS = {"cpu_verification", "final_ba"}
# No downward correction for brief bursts or work in sibling containers.
TRACKED = {
    "prepare",
    "main_mapping_ba",
    "continuation_mapper",
    "cpu_retrieval",
    "neural_feature_matching",
    "recapture_cache",
    "known_pose_seed",
    "final_triangulation",
    "superpoint_extraction",
    "preview_export",
}


def estimates(host: HostCapacity) -> dict[str, float]:
    """M3-informed launch estimates, not thread limits or hardware requirements."""
    width = host.cores
    # Scale short CPU bursts against the worker share, not the board count.
    peak = min(72, ceil(width * 0.31))
    costs = dict(
        CORE_COST,
        prepare=12,
        cpu=peak,
        cpu_retrieval=2,
        cpu_verification=peak,
        native_sift_extraction=11,
        main_feature_matching=ceil(host.threads * 0.95),
        superpoint_extraction=5,
        neural_feature_matching=2,
        final_ba=min(66, ceil(width * 0.21)),
        recapture_anchor_matching=17,
    )
    return {role: min(value, width * 0.40) for role, value in costs.items()}


@dataclass(frozen=True)
class AdaptiveBudget(CoreBudget):
    costs: Mapping[str, float]

    def fits(self, role: str) -> bool:
        return self.costs[role] <= self.free


def adaptive_budget(
    host: HostCapacity,
    now: float,
    sampled_at: float | None,
    busy_pct: float | None,
    available_gib: float,
    active: Iterable[tuple[int, str, float]],
    observed: Mapping[int, float],
) -> AdaptiveBudget | None:
    if (
        sampled_at is None
        or busy_pct is None
        or not 0 <= now - sampled_at <= 3
        or not 0 <= busy_pct <= 100
        or not isfinite(available_gib)
        or available_gib < host.ram_floor
    ):
        return None
    # Reduce admission continuously when memory approaches the local floor.
    ceiling = host.cores * (1 - HEADROOM) * min(1, available_gib / (2 * host.ram_floor))
    costs = estimates(host)
    reserved = warming = 0.0
    for ticket, role, began in active:
        cost = costs[role]
        sample = observed.get(ticket)
        if sampled_at - began < WARMUP_SECONDS:
            warming += cost
        elif role in TRACKED and sample is not None and 0 < sample <= host.cores:
            # Never credit zero, missing or out-of-domain process counters.
            cost = min(cost, max(1.5, cost / 3, sample * 1.25))
        reserved += cost
    return AdaptiveBudget(ceiling, host.cores * busy_pct / 100, reserved, warming, costs)
