"""Single-writer phase queue. The caller owns devices, process lifetimes and persistence."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import count
from math import isfinite

from .adaptive import BURSTS, ORDER, AdaptiveBudget, adaptive_budget
from .cores import CORE_COST, HEADROOM, CoreBudget, core_budget
from .hardware import CPU_STAGES, VIDEO_STAGES, DeviceBudget, Inventory
from .host import HostCapacity
from .policy import (
    CPU_BOUND,
    PRIORITY,
    PROFILES,
    Capacity,
    Load,
    admission_sm,
    capacity,
    host_target,
)

CARD_COUNTS = {"C3": 1, "D7": 2, "M0": 4, "M1": 4, "M2": 4, "M3": 4}


@dataclass(frozen=True)
class Board:
    total_mib: int
    free_mib: int
    sampled_at: float
    samples: Sequence[tuple[float, float | None]]
    # Only true with a verified device lease, healthy sensors and no foreign compute.
    eligible: bool
    observed_mib: Mapping[int, int] = field(default_factory=dict)
    uuid: str | None = None


@dataclass(frozen=True)
class Grant:
    ticket: int
    job: str
    role: str
    gpu: int | None
    started: float
    borrowed: bool = False


@dataclass
class _Job:
    stages: tuple[str, ...]
    home: int
    ticket: int
    index: int = 0
    state: str = "waiting"

    @property
    def role(self) -> str:
        return self.stages[self.index]


class NodeScheduler:
    """Schedule an explicit per-job stage sequence, never infer dependencies from priority."""

    @classmethod
    def unified(cls, host: HostCapacity, inventory: Inventory) -> "NodeScheduler":
        return cls("U1", inventory.ids, host=host, inventory=inventory)

    def __init__(
        self,
        mode: str,
        devices: Sequence[int],
        *,
        cpu_limit: int = 12,
        workers: int = 0,
        host: HostCapacity | None = None,
        inventory: Inventory | None = None,
    ):
        if type(cpu_limit) is not int or not 1 <= cpu_limit <= 12:
            raise ValueError("Expected a CPU slot ceiling in 1..12")
        if (mode in ("M4", "U1")) != isinstance(host, HostCapacity):
            raise ValueError("M4 and U1 require a measured host capacity")
        if (mode == "U1") != isinstance(inventory, Inventory):
            raise ValueError("Only U1 requires a verified GPU inventory")
        self.gpu_budgets: dict[int, DeviceBudget] = {}
        self.host = host
        if inventory is not None:
            if inventory.ids != tuple(devices):
                raise ValueError("Device list does not match the verified inventory")
            self.gpu_budgets = {d.index: DeviceBudget(d) for d in inventory.devices}
        elif (
            not devices
            or (mode != "M4" and len(devices) != CARD_COUNTS.get(mode))
            or len(set(devices)) != len(devices)
            or any(type(g) is not int or g not in range(4) for g in devices)
        ):
            raise ValueError("Expected distinct permitted GPUs for the selected mode")
        self.mode = mode
        self.weighted = mode in ("M3", "M4", "U1")
        if mode == "M3" and (
            type(workers) is not int or workers * (1 - HEADROOM) < max(CORE_COST.values())
        ):
            raise ValueError("M3 needs enough worker CPUs for the most expensive phase")
        self.workers = workers
        self.budget: CoreBudget | None = None
        self.cpu_roles = {"prepare", "cpu"}
        if mode == "U1":
            self.cpu_roles = set(CPU_STAGES)
        elif self.weighted:
            self.cpu_roles.update(("cpu_retrieval", "cpu_verification"))
        self.devices = tuple(devices)
        # Only the explicit C3 benchmark uses legacy limits, never U1.
        self.single = mode == "C3"
        self.grouped = mode in ("M0", "M1")
        self.group = {device: i // 2 for i, device in enumerate(devices)}
        self._tickets = count(1)
        self._jobs: dict[str, _Job] = {}
        self._active: dict[int, Grant] = {}
        self._cpu_ceiling = cpu_limit
        self._cap = min(6, self._cpu_ceiling)
        self._clock = self._last_budget = float("-inf")

    def submit_video(self, job: str) -> None:
        """Use the validated no-cache path with distinct retrieval and verification."""
        if self.mode != "U1":
            raise ValueError("The unified video path requires U1")
        self.submit(job, VIDEO_STAGES)

    def submit(
        self,
        job: str,
        stages: Sequence[str],
        *,
        home: int | None = None,
        build_recapture_cache: bool = False,
    ) -> None:
        """Exclude disabled cache stages before computing backlog or allocating tickets."""
        stages = tuple(
            role
            for role in stages
            if build_recapture_cache or role not in ("recapture_anchor_matching", "recapture_cache")
        )
        if not job or job in self._jobs or not stages:
            raise ValueError("Expected a unique job and a nonempty plan")
        if any(role not in PROFILES and role not in self.cpu_roles for role in stages):
            raise ValueError("Unknown stage")
        if self.mode == "U1":
            if build_recapture_cache:
                raise ValueError("U1 does not schedule recapture caches")
            for role in stages:
                if role not in CPU_STAGES and not any(
                    device.supports(role) for device in self.gpu_budgets.values()
                ):
                    raise ValueError(f"No configured GPU supports {role} and its VRAM floor")
            order = [VIDEO_STAGES.index(role) for role in stages]
            if order != sorted(set(order)):
                raise ValueError("Invalid or repeated video stage")
        if "prepare" in stages[1:]:
            raise ValueError("Preparation must be the first phase")
        if home is not None and (not self.grouped or home not in (0, 1)):
            raise ValueError("Home pair is only valid for M0 and M1")
        if home is None:
            backlog = [0, 0]
            if self.grouped:
                for entry in self._jobs.values():
                    if entry.state in ("waiting", "active", "cancelling"):
                        backlog[entry.home] += len(entry.stages) - entry.index
            home = int(backlog[1] < backlog[0])
        self._jobs[job] = _Job(stages, home, next(self._tickets))

    def status(self, job: str) -> str:
        return self._jobs[job].state

    def pending(self, job: str) -> str | None:
        entry = self._jobs[job]
        return entry.role if entry.state == "waiting" else None

    def forget(self, job: str) -> None:
        """Drop a completed attempt once its outcome is durably recorded by the caller."""
        if self.status(job) not in ("completed", "cancelled", "failed"):
            raise ValueError("Cannot forget a live attempt")
        del self._jobs[job]

    def cancel(self, job: str) -> Grant | None:
        """Do not recycle running capacity until the supervisor confirms exit."""
        entry = self._jobs[job]
        if entry.state == "waiting":
            entry.state = "cancelled"
        if entry.ticket in self._active:
            entry.state = "cancelling"
            return self._active[entry.ticket]
        return None

    def finish(self, ticket: int, *, success: bool) -> None:
        """Call only after process exit and output validation. A ticket is single-use."""
        grant = self._active.pop(ticket)
        entry = self._jobs[grant.job]
        if entry.state == "cancelling":
            entry.state = "cancelled"
        elif not success:
            entry.state = "failed"
        elif entry.index + 1 == len(entry.stages):
            entry.state = "completed"
        else:
            entry.index += 1
            entry.ticket = next(self._tickets)
            entry.state = "waiting"

    def _grant(self, name: str, gpu: int | None, now: float) -> Grant:
        entry = self._jobs[name]
        borrowed = self.grouped and gpu is not None and self.group[gpu] != entry.home
        grant = Grant(entry.ticket, name, entry.role, gpu, now, borrowed)
        entry.state = "active"
        self._active[grant.ticket] = grant
        return grant

    def _cpu_limit(self, now: float, busy: float | None, available: float) -> int:
        if self.single:
            return self._cap
        target = min(self._cpu_ceiling, host_target(busy, available))
        if now - self._last_budget >= 1:
            self._cap = min(target, self._cap + 1)
            self._last_budget = now
        else:
            self._cap = min(target, self._cap)
        return self._cap

    def _space(self, gpu: int, board: Board, now: float) -> Capacity | None:
        profile = self.gpu_budgets.get(gpu)
        if profile and (
            board.uuid != profile.card.uuid
            or type(board.total_mib) is not int
            or board.total_mib != profile.card.total_mib
            or type(board.free_mib) is not int
            or not 0 <= board.free_mib <= board.total_mib
        ):
            return None
        sm = admission_sm(board.samples, now, single=self.single)
        if sm is None:
            return None
        live = [g for g in self._active.values() if g.gpu == gpu]
        observed = {
            g.ticket: board.observed_mib.get(g.ticket, 0)
            for g in live
            if g.started <= board.sampled_at
        }
        if any(type(v) is not int or v < 0 for v in observed.values()) or (
            sum(observed.values()) > board.total_mib - board.free_mib
        ):
            observed.clear()
        if profile:
            for grant in live:
                if grant.ticket in observed:
                    profile.observe(grant.role, observed[grant.ticket])
        loads = [
            Load(
                g.role,
                now - g.started,
                observed.get(g.ticket, 0),
                profile.mib[g.role] if profile else 0,
            )
            for g in live
        ]
        return capacity(board.total_mib, board.free_mib, sm, loads)

    def next_grant(
        self,
        now: float,
        boards: Mapping[int, Board],
        *,
        cpu_busy: float | None,
        available_gib: float,
        cpu_sample_at: float | None = None,
        observed_cores: Mapping[int, float] | None = None,
        ready: set[str] | None = None,
    ) -> Grant | None:
        """Atomically select and reserve one stage in this single-writer planning loop."""
        if not isfinite(now) or now < self._clock:
            raise ValueError("Expected a monotonic clock")
        self._clock = now
        active = self._active.values()
        if self.host is not None:
            self.budget = adaptive_budget(
                self.host,
                now,
                cpu_sample_at,
                cpu_busy,
                available_gib,
                ((g.ticket, g.role, g.started) for g in active),
                observed_cores or {},
            )
            if self.budget is None:
                return None
            room = True
        elif self.weighted:
            self.budget = core_budget(
                self.workers,
                now,
                cpu_sample_at,
                cpu_busy,
                available_gib,
                ((g.role, g.started) for g in active),
            )
            if self.budget is None:
                return None
            room = True
        else:
            cap = self._cpu_limit(now, cpu_busy, available_gib)
            room = sum(g.role in CPU_BOUND for g in active) < cap
        preparing = sum(g.role == "prepare" for g in active)
        limit = self.host.preparations if self.host else 8
        heads: dict[tuple[int, str], str] = {}
        for name, entry in self._jobs.items():
            if entry.state != "waiting" or (ready is not None and name not in ready):
                continue
            role = entry.role
            if self.host is None and self.budget is not None and not self.budget.fits(role):
                continue
            if (role in CPU_BOUND and not room) or (role == "prepare" and preparing >= limit):
                continue
            key = entry.home, role
            if key not in heads or entry.ticket < self._jobs[heads[key]].ticket:
                heads[key] = name
        cpu = [name for (_, role), name in heads.items() if role in self.cpu_roles]
        if cpu and self.host is None:

            def cpu_key(name: str) -> tuple[bool, int]:
                entry = self._jobs[name]
                return self.weighted and entry.role == "prepare", entry.ticket

            return self._grant(min(cpu, key=cpu_key), None, now)

        options = []
        for gpu in self.devices:
            board = boards.get(gpu)
            if not board or board.eligible is not True or not 0 <= now - board.sampled_at <= 3:
                continue
            profile = self.gpu_budgets.get(gpu)
            space = self._space(gpu, board, now)
            if space is None:
                continue
            for (home, role), name in heads.items():
                if role in self.cpu_roles:
                    continue
                local = not self.grouped or self.group[gpu] == home
                if not local and self.mode == "M0":
                    continue
                if profile and not profile.supports(role):
                    continue
                required = profile.mib[role] + profile.card.guard_mib if profile else 0
                if space.fits(role, single=self.single, required_mib=required):
                    # Drain feasible home decisions first. Recompute after every grant.
                    key = (local, PRIORITY[role], -self._jobs[name].ticket, space.score(role, gpu))
                    options.append((key, name, gpu))
        if isinstance(self.budget, AdaptiveBudget):
            # Only consider a GPU burst once a suitable device actually exists.
            candidates = [(name, None) for name in cpu]
            candidates.extend((name, gpu) for _, name, gpu in sorted(options, reverse=True))
            candidates.sort(
                key=lambda pair: (-ORDER[self._jobs[pair[0]].role], self._jobs[pair[0]].ticket)
            )
            hold_back = False
            for name, device in candidates:
                role = self._jobs[name].role
                if hold_back and self.budget.costs[role] > min(5, self.budget.ceiling * 0.05):
                    continue
                if self.budget.fits(role):
                    return self._grant(name, device, now)
                if role in BURSTS:
                    # Drain competing CPU bursts, but allow light GPU backfill.
                    hold_back = True
            return None
        if not options:
            return None
        _, name, gpu = max(options)
        return self._grant(name, gpu, now)
