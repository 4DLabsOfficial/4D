"""Host demand and sampled live-process attribution for calibration only."""

from collections import Counter
import os
from pathlib import Path
import time
from .host import HostMeter


class Meter:
    def __init__(self, workers, cg, host):
        self.workers = HostMeter(tuple(workers), host)
        self.group = cg
        self.hz = os.sysconf("SC_CLK_TCK")
        self.previous = {}
        self.last = time.monotonic()
        self.workers.read(self.last)
        self.last_good = self.last

    def sample(self, jobs):
        now = time.monotonic()
        dt = now - self.last
        cpu, free = self.workers.read(now)
        if cpu is not None and dt <= 5:
            self.last_good = now
        else:
            cpu = None
        if now - self.last_good > 60:
            raise RuntimeError("Missing fresh worker counters for one minute")
        roots = {p.pid: k for k, p in jobs.items() if p.returncode is None}
        parents, counters = {}, {}
        for line in (self.group / "cgroup.procs").read_text().splitlines():
            pid = int(line)
            try:
                values = (Path("/proc") / line / "stat").read_bytes().rsplit(b") ", 1)[1].split()
                parents[pid] = int(values[1])
                counters[pid, int(values[19])] = int(values[11]) + int(values[12])
            except (OSError, ValueError, IndexError):
                continue
        cores = Counter()
        for key, value in counters.items():
            parent = key[0]
            seen = set()
            while parent in parents and parent not in roots and parent not in seen:
                seen.add(parent)
                parent = parents[parent]
            if parent in roots and key in self.previous:
                cores[roots[parent]] += max(0, value - self.previous[key]) / (dt * self.hz)
        self.last = now
        self.previous = counters
        return dict(at=now, cpu=cpu, free_gib=free, interval=dt, live_job_cores=dict(cores))
