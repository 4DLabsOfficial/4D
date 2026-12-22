"""Timestamped CUPTI admission telemetry. Never substitute GPU engine busy for SM."""

from collections import deque
from math import isfinite
from threading import Lock

from .policy import admission_sm

PERIOD_NS = 10_000_000
MAX_AGE = 3.0
MIN_WINDOW_NS = 500_000_000
MAX_WINDOW_NS = 2_500_000_000


class Counter:
    """Consume SM2 start_ns end_ns count activity from a local CLOCK_MONOTONIC reader."""

    def __init__(self, now: float):
        self.samples: deque[tuple[float, float]] = deque(maxlen=10)
        self.lock = Lock()
        self.last_line = now
        self.last_valid: float | None = None
        self.end_ns = 0
        self.closed = False
        self.rejected = 0
        self.reason: str | None = "starting"
        self.count: int | None = None
        self.window_ns: int | None = None

    def ingest(self, line: str, now: float) -> str | None:
        with self.lock:
            if self.closed:
                return "eof"
            self.last_line = now
            self.count = self.window_ns = None
            try:
                tag, start, end, count, activity = line.split()
                begin_ns, end_ns, n = int(start), int(end), int(count)
                span = end_ns - begin_ns
                value = float(activity)
                at = end_ns / 1e9
                self.count, self.window_ns = n, span
            except (ValueError, OverflowError):
                self.reason = "format"
            else:
                if tag != "SM2":
                    self.reason = "version"
                elif begin_ns < 0 or begin_ns < self.end_ns or end_ns <= begin_ns:
                    self.reason = "sequence"
                elif not isfinite(now) or not 0 <= now - at <= MAX_AGE:
                    self.reason = "clock"
                elif not MIN_WINDOW_NS <= span <= MAX_WINDOW_NS:
                    self.reason = "window"
                elif not 75 * span <= n * PERIOD_NS * 100 <= 130 * span:
                    self.reason = "rate"
                elif not 0 <= value <= 100:
                    self.reason = "value"
                else:
                    if begin_ns != self.end_ns:
                        self.samples.clear()
                    self.samples.append((at, value))
                    self.last_valid = at
                    self.end_ns = end_ns
                    self.reason = None
                    return None
            self.samples.clear()
            self.rejected += 1
            return self.reason

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.samples.clear()

    def snapshot(self, now: float, *, single: bool = False) -> dict:
        with self.lock:
            age = None if self.last_valid is None else now - self.last_valid
            gap = max(0.0, now - self.last_line)
            samples = tuple(self.samples)
            sm = admission_sm(samples, now, single=single)
            if self.closed:
                reason = "eof"
            elif gap > MAX_AGE or (age is not None and age > MAX_AGE):
                reason = "stale"
            elif sm is None:
                reason = self.reason or "warming"
            else:
                reason = None
            return dict(
                sm=samples[-1][1] if samples and age is not None and 0 <= age <= MAX_AGE else None,
                admission_sm=sm,
                sample_count=self.count,
                window_ns=self.window_ns,
                invalid_count=self.rejected,
                invalid_reason=self.reason,
                valid_age=age,
                heartbeat_age=gap,
                fault=reason,
                samples=samples,
            )


class StallGuard:
    """Do not cancel healthy work because another device has missing SM data."""

    def __init__(self, timeout: float = 180):
        self.timeout = timeout
        self.since: float | None = None

    def blocked(self, now: float, *, progress_possible: bool) -> bool:
        if progress_possible:
            self.since = None
        elif self.since is None:
            self.since = now
        return self.since is not None and now - self.since >= self.timeout
