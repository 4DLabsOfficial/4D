"""Bind synchronous stage requests to a physical U1 inventory."""

from .node import Board, NodeScheduler


class Dispatch:
    def __init__(self, layout):
        self.node = NodeScheduler.unified(layout.host, layout.inventory)
        self.live = {}
        self.tickets = {}

    def cancel(self, task):
        name = self.live.pop(task["job"])
        self.node.cancel(name)
        self.node.forget(name)

    def submit(self, task):
        job = task["job"]
        if job in self.live:
            raise ValueError("Overlapping requests for a single reconstruction")
        name = str(task["ticket"])
        self.node.submit(name, [task["role"]])
        self.live[job] = name

    def pick(self, now, cards, history, budget, active, waiting):
        boards = {}
        for gpu, data in cards.items():
            tracker = history[gpu]
            snapshot = tracker.snapshot(now)
            samples = snapshot["samples"]
            healthy = not data.get("blocked") and snapshot["fault"] is None
            observed = {
                t["lease"]: data["observed"][t["job"]]
                for t in active.values()
                if t["gpu"] == gpu
                and t["begin"] <= data["sampled_at"]
                and t["job"] in data["observed"]
            }
            boards[int(gpu)] = Board(
                data["total"],
                data["free"],
                data["sampled_at"],
                samples,
                healthy,
                observed,
                data["uuid"],
            )
        grant = self.node.next_grant(
            now,
            boards,
            cpu_busy=budget["cpu"],
            available_gib=budget["free_gib"],
            cpu_sample_at=budget.get("cpu_sample_at", budget["at"]),
            observed_cores={
                self.tickets[job]: value
                for job, value in budget["live_job_cores"].items()
                if job in self.tickets
            },
        )
        if not grant:
            return None
        key = next(k for k, t in waiting.items() if str(t["ticket"]) == grant.job)
        task = waiting[key]
        gpu = "cpu" if grant.gpu is None else str(grant.gpu)
        b = self.node.budget
        task.update(
            lease=grant.ticket,
            borrowed=grant.borrowed,
            core_free=b.free,
            core_cost=b.costs[grant.role],
            core_measured=b.measured,
            core_reserved=b.reserved,
            core_warming=b.warming,
            core_ceiling=b.ceiling,
            core_sample_at=budget.get("cpu_sample_at", budget["at"]),
        )
        self.tickets[task["job"]] = grant.ticket
        return key, gpu

    def describe(self, sample, visible, waiting):
        from .adaptive import adaptive_budget

        now = sample["at"]
        b = adaptive_budget(
            self.node.host,
            now,
            sample.get("cpu_sample_at", now),
            sample["cpu"],
            sample["free_gib"],
            [(t["lease"], t["role"], t["begin"]) for t in visible.values()],
            {self.tickets[j]: v for j, v in sample["live_job_cores"].items()},
        )
        if b is None:
            return dict(ready=False)
        return dict(
            ready=True,
            free=b.free,
            ceiling=b.ceiling,
            measured=b.measured,
            reserved=b.reserved,
            warming=b.warming,
            shortfall={t["role"]: max(0, b.costs[t["role"]] - b.free) for t in waiting.values()},
        )

    def release(self, task):
        job = task["job"]
        ticket = self.tickets.pop(job)
        if task["lease"] != ticket or self.live.pop(job) != str(task["ticket"]):
            raise ValueError("Unexpected lease")
        self.node.finish(ticket, success=True)
        self.node.forget(str(task["ticket"]))
