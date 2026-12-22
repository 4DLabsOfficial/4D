"""Physical GPU inventory and device-local estimates for the single-host U1 policy."""

from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil

from .policy import PROFILES

# Dependency order for ordinary 600/250 video. No cache or optional rescue stages.
VIDEO_STAGES = (
    "prepare",
    "native_sift_extraction",
    "main_feature_matching",
    "main_mapping_ba",
    "cpu_retrieval",
    "superpoint_extraction",
    "neural_feature_matching",
    "cpu_verification",
    "known_pose_seed",
    "continuation_mapper",
    "final_triangulation",
    "final_ba",
    "training",
    "preview_export",
    "sog_conversion",
)
CPU_STAGES = frozenset({"prepare", "cpu_retrieval", "cpu_verification"})
GPU_STAGES = frozenset(VIDEO_STAGES) - CPU_STAGES
DEFAULT_ALLOWED = (0, 1, 2, 3)
U1_COUNTS = (1, 2, 4, 6, 8)


def validate_devices(devices: Sequence[int], allowed: Sequence[int]) -> None:
    for ids in (devices, allowed):
        if not ids or any(type(i) is not int or i < 0 for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("Expected distinct non-negative physical GPU IDs")
    if not set(devices).issubset(allowed):
        raise ValueError("GPU request exceeds the operator allowlist")


def validate_unified(devices: Sequence[int], allowed: Sequence[int]) -> None:
    """Check the configured pool once; live availability may be any subset of it."""
    validate_devices(devices, allowed)
    if len(devices) not in U1_COUNTS:
        raise ValueError(f"U1 requires a configured GPU count in {U1_COUNTS}")


@dataclass(frozen=True)
class Device:
    index: int
    uuid: str
    model: str
    total_mib: int
    # The supervisor can restrict a board after checking native kernel support.
    phases: frozenset[str] = GPU_STAGES

    def __post_init__(self):
        if (
            not self.uuid.startswith("GPU-")
            or not self.uuid[4:].strip()
            or not self.model.strip()
            or self.model == "[N/A]"
            or type(self.total_mib) is not int
            or self.total_mib <= 0
            or not isinstance(self.phases, frozenset)
            or not self.phases <= GPU_STAGES
        ):
            raise ValueError("Invalid physical GPU description")

    @property
    def guard_mib(self) -> int:
        # Leave space for driver/context allocations outside the individual leases.
        return max(512, min(2048, ceil(self.total_mib * 0.04)))


@dataclass(frozen=True)
class Inventory:
    devices: tuple[Device, ...]
    allowed: tuple[int, ...] = DEFAULT_ALLOWED

    def __post_init__(self):
        object.__setattr__(self, "devices", tuple(self.devices))
        object.__setattr__(self, "allowed", tuple(self.allowed))
        validate_unified(self.ids, self.allowed)
        if len({d.uuid for d in self.devices}) != len(self.devices):
            raise ValueError("Duplicate physical GPU UUID")

    @property
    def ids(self) -> tuple[int, ...]:
        return tuple(d.index for d in self.devices)


class DeviceBudget:
    """Keep separate high-water marks, including for different cards of the same model."""

    def __init__(self, card: Device):
        self.card = card
        self.mib = {role: PROFILES[role].mib for role in card.phases}

    def supports(self, role: str) -> bool:
        return role in self.mib and self.mib[role] + self.card.guard_mib <= self.card.total_mib

    def observe(self, role: str, peak_mib: int) -> None:
        # Only verified, ticket-attributed process usage, never whole-board usage.
        # Cap the reserve at a full usable card; never shrink the reference floor.
        target = min(self.card.total_mib - self.card.guard_mib, (peak_mib * 11 + 9) // 10)
        self.mib[role] = max(self.mib[role], target)
