"""Opt-in single-writer adapter for synchronous phase requests from video workers."""

from collections.abc import Mapping

from .hardware import Inventory
from .host import HostCapacity
from .node import Board, Grant, NodeScheduler


class PhaseController:
    """Grant work only when a worker is ready. The supervisor owns processes and locks."""

    def __init__(self, host: HostCapacity, inventory: Inventory):
        self.plan = NodeScheduler.unified(host, inventory)
        self.ready: set[str] = set()
        self.live: dict[str, Grant] = {}

    def start(self, job: str) -> None:
        self.plan.submit_video(job)
        self.ready.add(job)

    def request(self, job: str, role: str) -> None:
        if job in self.ready or not role or self.plan.pending(job) != role:
            raise ValueError("Duplicate, overlapping or out-of-order phase request")
        self.ready.add(job)

    def pick(
        self,
        now: float,
        boards: Mapping[int, Board],
        *,
        cpu_busy: float | None,
        cpu_sample_at: float,
        available_gib: float,
        observed_cores: Mapping[int, float] | None = None,
    ) -> Grant | None:
        grant = self.plan.next_grant(
            now,
            boards,
            cpu_busy=cpu_busy,
            cpu_sample_at=cpu_sample_at,
            available_gib=available_gib,
            observed_cores=observed_cores,
            ready=self.ready,
        )
        if grant:
            self.ready.remove(grant.job)
            self.live[grant.job] = grant
        return grant

    def binding(self, grant: Grant) -> str:
        """Bind a child to a stable GPU UUID, or hide CUDA for a CPU-only process."""
        if self.live.get(grant.job) != grant:
            raise ValueError("Stale grant")
        return "" if grant.gpu is None else self.plan.gpu_budgets[grant.gpu].card.uuid

    def release(self, grant: Grant, *, success: bool) -> None:
        if self.live.get(grant.job) != grant:
            raise ValueError("Stale grant")
        self.plan.finish(grant.ticket, success=success)
        del self.live[grant.job]

    def cancel(self, job: str) -> Grant | None:
        self.ready.discard(job)
        return self.plan.cancel(job)
