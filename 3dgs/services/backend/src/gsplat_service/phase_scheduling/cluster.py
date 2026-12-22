"""Cluster V1 reference decisions. Single-writer simulation, not a distributed lock."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from math import isfinite


@dataclass(frozen=True)
class Offer:
    """A job-specific node forecast. Times in seconds on the planner's clock."""

    node: str
    received_at: float
    eligible: bool
    fetch_s: float
    wait_s: float
    compute_s: float
    publish_s: float
    cache_hit: bool = False
    # Live attempts already included in wait_s. Do not charge them again.
    included: frozenset[tuple[str, int]] = frozenset()


@dataclass(frozen=True)
class Attempt:
    job: str
    generation: int
    node: str


@dataclass
class _Record:
    digest: str
    generation: int = 0
    owner: Attempt | None = None
    expires: float = 0
    reserved_s: float = 0
    terminal: str | None = None


@dataclass
class ClusterPlanner:
    """Reference ledger. Persist each transition transactionally before using it across hosts."""

    ttl: float = 30
    max_report_age: float = 6
    prefer_recapture_cache: bool = False
    _jobs: dict[str, _Record] = field(default_factory=dict, init=False)
    _cancelled: set[str] = field(default_factory=set, init=False)
    _time: float = field(default=float("-inf"), init=False)

    def __post_init__(self):
        if not all(isfinite(x) and x > 0 for x in (self.ttl, self.max_report_age)):
            raise ValueError("Timeouts must be positive and finite")

    def _advance(self, now: float):
        if not isfinite(now) or now < self._time:
            raise ValueError("Expected a monotonic clock")
        self._time = now

    def accept(self, job: str, digest: str) -> bool:
        if not job or not digest:
            raise ValueError("Missing job identity")
        if job in self._cancelled:
            return False
        if job in self._jobs:
            if self._jobs[job].digest != digest:
                raise ValueError("Conflicting job payload")
            return False
        self._jobs[job] = _Record(digest)
        return True

    def cancel(self, job: str) -> Attempt | None:
        """Cancellation can precede delivery. Return the owner to signal, if any."""
        row = self._jobs.get(job)
        if row and row.terminal == "completed":
            return None
        self._cancelled.add(job)
        if row:
            row.terminal = "cancelled"
            return row.owner
        return None

    def assign(self, job: str, offers: Iterable[Offer], now: float) -> Attempt | None:
        self._advance(now)
        row = self._jobs[job]
        if row.owner or row.terminal:
            return None
        choices = []
        for offer in offers:
            if not offer.node or not offer.eligible:
                continue
            if not 0 <= now - offer.received_at <= self.max_report_age:
                continue
            times = (offer.fetch_s, offer.wait_s, offer.compute_s, offer.publish_s)
            if not all(isfinite(x) and x >= 0 for x in times):
                continue
            # A second placement may arrive before the node reports the first one.
            pending = sum(
                other.reserved_s
                for key, other in self._jobs.items()
                if other.owner
                and other.owner.node == offer.node
                and (key, other.generation) not in offer.included
            )
            completion = sum(times) + pending
            if not isfinite(completion):
                continue
            preferred = self.prefer_recapture_cache and offer.cache_hit
            choices.append((not preferred, completion, offer.node, offer.compute_s))
        if not choices:
            return None
        _, _, node, cost = min(choices)
        row.generation += 1
        row.owner = Attempt(job, row.generation, node)
        row.expires = now + self.ttl
        row.reserved_s = cost
        return row.owner

    def renew(self, attempt: Attempt, now: float) -> bool:
        self._advance(now)
        row = self._jobs[attempt.job]
        if row.owner != attempt or row.terminal or now >= row.expires:
            return False
        row.expires = now + self.ttl
        return True

    def retire(self, attempt: Attempt, now: float, *, fenced: bool) -> bool:
        """Release only after the caller has fenced the expired or cancelled owner."""
        self._advance(now)
        row = self._jobs[attempt.job]
        if not fenced or row.owner != attempt or (not row.terminal and now < row.expires):
            return False
        row.owner = None
        return True

    def commit(self, attempt: Attempt, now: float) -> bool:
        """Single successful transition after the caller validates attempt-scoped artifacts."""
        self._advance(now)
        row = self._jobs[attempt.job]
        if row.owner != attempt or row.terminal or now >= row.expires:
            return False
        row.terminal = "completed"
        row.owner = None
        return True
