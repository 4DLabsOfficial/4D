"""Read the worker CPU set and visible cgroup v2 ceilings; never change host settings."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from .cores import WorkerMeter


@dataclass(frozen=True)
class HostCapacity:
    cores: float
    ram_gib: float
    threads: int

    def __post_init__(self):
        if not (
            isfinite(self.cores)
            and self.cores >= 2
            and isfinite(self.ram_gib)
            and self.ram_gib >= 8
            and type(self.threads) is int
            and self.threads > 0
        ):
            raise ValueError("Insufficient or invalid M4 scheduling capacity")

    @property
    def ram_floor(self) -> float:
        return min(64.0, max(4.0, self.ram_gib / 8))

    @property
    def preparations(self) -> int:
        return min(8, max(1, int(min(self.cores / 16, self.ram_gib / 8))))


def hierarchy(root: Path = Path("/sys/fs/cgroup"), proc: Path = Path("/proc")) -> list[Path]:
    """The controller must run in the same resource domain as the workers."""
    paths = [
        line[3:]
        for line in (proc / "self/cgroup").read_text().splitlines()
        if line.startswith("0::")
    ]
    if len(paths) != 1 or not paths[0].startswith("/") or ".." in Path(paths[0]).parts:
        raise ValueError("Cannot resolve a unified cgroup")
    leaf = root / paths[0].lstrip("/")
    if not (root / "cgroup.controllers").exists() or not (leaf / "cpu.stat").is_file():
        raise ValueError("Missing cgroup v2 counters")
    groups = [leaf]
    while groups[-1] != root:
        groups.append(groups[-1].parent)
    return groups


def memory_limits(proc: Path, groups: list[Path]) -> tuple[float, float]:
    mem = {
        k: int(v.split()[0]) / 2**20
        for k, v in (line.split(":", 1) for line in (proc / "meminfo").read_text().splitlines())
        if k in {"MemTotal", "MemAvailable"}
    }
    total, free = mem["MemTotal"], mem["MemAvailable"]
    for group in groups:
        limit = group / "memory.max"
        if limit.exists() and (raw := limit.read_text().strip()) != "max":
            maximum = int(raw) / 2**30
            current = int((group / "memory.current").read_text()) / 2**30
            total = min(total, maximum)
            free = min(free, maximum - current)
    return total, max(0.0, free)


def cpu_limits(groups: list[Path]) -> dict[Path, float]:
    limits = {}
    for group in groups:
        limit = group / "cpu.max"
        if limit.exists():
            quota, period = limit.read_text().split()
            if quota != "max":
                limits[group] = int(quota) / int(period)
    return limits


def detect_capacity(
    workers: int, threads: int, proc: Path = Path("/proc"), root: Path = Path("/sys/fs/cgroup")
) -> HostCapacity:
    if type(workers) is not int or type(threads) is not int or threads < 1:
        raise ValueError("Invalid CPU layout")
    groups = hierarchy(root, proc)
    cores = min([float(workers), *cpu_limits(groups).values()])
    ram, _ = memory_limits(proc, groups)
    return HostCapacity(cores, ram, max(1, min(threads, int(cores))))


class HostMeter:
    """Report a single busy fraction relative to the effective worker budget."""

    def __init__(
        self,
        workers: tuple[int, ...],
        capacity: HostCapacity,
        proc: Path = Path("/proc"),
        root: Path = Path("/sys/fs/cgroup"),
    ):
        self.proc = proc
        self.groups = hierarchy(root, proc)
        self.meter = WorkerMeter(workers)
        self.capacity = capacity
        self.width = len(workers)
        if self.width != len(set(workers)) or self.width < capacity.cores:
            raise ValueError("Worker layout does not match the host capacity")
        self.limits = cpu_limits(self.groups)
        self.previous: tuple[float, dict[Path, int]] | None = None

    def read(self, now: float) -> tuple[float | None, float]:
        total, free = memory_limits(self.proc, self.groups)
        if (
            total != self.capacity.ram_gib
            or self.limits != cpu_limits(self.groups)
            or not isfinite(now)
        ):
            raise ValueError("Invalid clock or changed resource limits; repeat preflight")
        host = self.meter.read(self.proc / "stat")
        usage = {
            group: int(
                dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())[
                    "usage_usec"
                ]
            )
            for group in self.limits
        }
        prior = self.previous
        self.previous = now, usage
        if not prior or host is None or not 0 < now - prior[0] <= 5:
            return None, free
        # Each parent quota may be shared with sibling services.
        available = min(self.width * (1 - host / 100), self.capacity.cores)
        for group, limit in self.limits.items():
            delta = usage[group] - prior[1][group]
            if delta < 0:
                return None, free
            available = min(available, limit - delta / ((now - prior[0]) * 1e6))
        return 100 * (1 - max(0, available) / self.capacity.cores), free
