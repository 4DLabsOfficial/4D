"""Phase profiles and admission rules shared by single- and multi-board plans."""

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite

WARMUP_S = 5.0
MAPPING = ("main_mapping_ba", "continuation_mapper")
HEAVY = (*MAPPING, "training")
CPU_BOUND = frozenset(
    {
        "native_sift_extraction",
        "main_feature_matching",
        *MAPPING,
        "known_pose_seed",
        "final_triangulation",
        "final_ba",
        "recapture_anchor_matching",
        "recapture_cache",
        "feature_matching",
        "cpu",
    }
)


@dataclass(frozen=True)
class Demand:
    mib: int
    reserve: int
    c3_ceiling: int
    d7_ceiling: int
    contention: int = 0


# Low to high priority. Ceilings are effective SM activity, not free headroom.
PROFILES = {
    "caspar_capability_probe": Demand(2048, 35, 80, 80),
    "native_sift_extraction": Demand(2048, 46, 55, 55),
    "feature_matching": Demand(8192, 100, 50, 50),
    "main_feature_matching": Demand(4096, 98, 40, 55, 8),
    "main_match_rescue": Demand(14848, 100, 40, 40),
    "main_mapping_ba": Demand(1536, 97, 45, 60, 6),
    "superpoint_extraction": Demand(2304, 65, 60, 65),
    "neural_feature_matching": Demand(3584, 60, 60, 70, 10),
    "known_pose_seed": Demand(4096, 70, 60, 60),
    "continuation_mapper": Demand(3072, 80, 50, 65, 6),
    "final_triangulation": Demand(2304, 65, 70, 70),
    "final_ba": Demand(8192, 100, 50, 50),
    "training": Demand(4096, 92, 60, 70, 16),
    "recapture_anchor_matching": Demand(5632, 100, 70, 70),
    "recapture_cache": Demand(8192, 100, 70, 70),
    "preview_export": Demand(2048, 22, 85, 85),
    "sog_conversion": Demand(2048, 100, 50, 65),
}
PRIORITY = {role: rank for rank, role in enumerate(PROFILES, 1)}


def host_target(busy_pct: float | None, available_gib: float) -> int:
    """D7 host-wide CPU phase budget; applied once per node, not once per pair."""
    if not isfinite(available_gib) or available_gib < 64:
        return 0
    if busy_pct is None or not 0 <= busy_pct <= 100 or available_gib < 128:
        return 6
    return 6 if busy_pct >= 80 else 8 if busy_pct >= 70 else 10 if busy_pct >= 60 else 12


def admission_sm(
    samples: Sequence[tuple[float, float | None]], now: float, *, single: bool
) -> float | None:
    """Use the fresh suffix of validated CUPTI samples (time, activity or invalid marker)."""
    values = []
    previous = None
    for at, value in reversed(samples[-10:]):
        if (
            not isfinite(at)
            or at > now
            or value is None
            or not 0 <= value <= 100
            or now - at > (5.5 if single else 5)
        ):
            break
        if previous is None:
            if now - at > 3:
                return None
        elif not 0 < previous - at <= 3:
            break
        previous = at
        values.append(value)
    if len(values) < 2:
        return None
    if single:
        return max(values)
    values.sort()
    p = 0.9 * (len(values) - 1)
    i = int(p)
    return values[i] + (values[i + 1] - values[i]) * (p - i)


@dataclass(frozen=True)
class Load:
    role: str
    age_s: float
    observed_mib: int = 0
    reserve_mib: int = 0


@dataclass(frozen=True)
class Capacity:
    free_mib: int
    busy_pct: float
    roles: tuple[str, ...]

    def fits(self, role: str, *, single: bool, required_mib: int = 0) -> bool:
        profile = PROFILES[role]
        ceiling = profile.c3_ceiling if single else profile.d7_ceiling
        if self.free_mib < max(profile.mib, required_mib) or self.busy_pct > ceiling:
            return False
        if role not in HEAVY:
            return True
        if sum(r in HEAVY for r in self.roles) >= (4 if single else 7):
            return False
        limit = 4 if role == "training" and not single else 2
        return self.roles.count(role) < limit

    def score(self, role: str, gpu: int) -> tuple:
        remaining = 100 - self.busy_pct
        demand = PROFILES[role]
        return (
            remaining - self.roles.count(role) * demand.contention,
            remaining,
            -len(self.roles),
            self.free_mib - demand.mib,
            -gpu,
        )


def capacity(
    total_mib: int, free_mib: int, sm: float | None, active: Sequence[Load]
) -> Capacity | None:
    """Deduct only unobserved VRAM; hold compute reservations for five seconds."""
    if (
        sm is None
        or not 0 <= sm <= 100
        or not isfinite(total_mib)
        or not 0 <= free_mib <= total_mib
    ):
        return None
    if any(not isfinite(a.age_s) or a.age_s < 0 for a in active):
        return None
    credit = all(a.observed_mib >= 0 for a in active) and (
        sum(a.observed_mib for a in active) <= total_mib - free_mib
    )
    pending = sum(
        max(0, max(PROFILES[a.role].mib, a.reserve_mib) - (a.observed_mib if credit else 0))
        for a in active
    )
    warming = sum(PROFILES[a.role].reserve for a in active if a.age_s < WARMUP_S)
    return Capacity(
        max(0, free_mib - pending), min(100, sm + warming), tuple(a.role for a in active)
    )
