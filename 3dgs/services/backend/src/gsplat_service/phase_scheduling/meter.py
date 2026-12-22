"""Host demand and sampled live-process attribution for calibration only."""

import os
import time
from collections import Counter
from pathlib import Path
from threading import Event, Thread

from .host import HostMeter


class Meter:
    def __init__(self, workers, cg, host):
        self.workers = HostMeter(tuple(workers), host)
        self.group = cg
        self.hz = os.sysconf("SC_CLK_TCK")
        self.previous = {}
        self.last = time.monotonic()
        self.latest = (self.last, *self.workers.read(self.last))
        self.stop = Event()

    def start(self, stack):
        # A slow driver query must not lengthen the host counter interval.
        thread = Thread(target=self._monitor, name="host-budget", daemon=True)
        thread.start()
        stack.callback(thread.join, 2)
        stack.callback(self.stop.set)

    def _monitor(self):
        while not self.stop.wait(1):
            at = time.monotonic()
            try:
                self.latest = (at, *self.workers.read(at))
            except (OSError, ValueError, KeyError, IndexError):
                # Fail closed until the next valid reading, without killing running jobs.
                self.latest = (at, None, 0.0)

    def sample(self, jobs):
        sampled_at, cpu, free = self.latest
        now = time.monotonic()
        dt = now - self.last
        if not 0 <= now - sampled_at <= 3:
            cpu = None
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
            if 0 < dt <= 5 and parent in roots and key in self.previous:
                cores[roots[parent]] += max(0, value - self.previous[key]) / (dt * self.hz)
        self.last = now
        self.previous = counters
        return dict(at=now, cpu_sample_at=sampled_at, cpu=cpu, free_gib=free,
                    interval=dt, live_job_cores=dict(cores))
