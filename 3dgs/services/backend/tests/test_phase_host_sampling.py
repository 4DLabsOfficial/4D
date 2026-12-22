"""Host readings must not depend on how long the GPU driver takes."""

from contextlib import ExitStack
from threading import Event

from gsplat_service.phase_scheduling import meter


def test_driver_stall_does_not_abort_or_credit_stale_counters(tmp_path, monkeypatch):
    (tmp_path / "cgroup.procs").touch()
    clock = [1.0]
    tick = Event()
    failed = Event()

    class Reader:
        def read(self, now):
            if now == 62:
                failed.set()
                raise OSError("transient counter failure")
            if now == 64:
                tick.set()
            return (None if now == 1 else 24.0), 55.0

    monkeypatch.setattr(meter, "HostMeter", lambda *_: Reader())
    monkeypatch.setattr(meter, "time", type("Clock", (), {"monotonic": lambda: clock[0]}))
    probe = meter.Meter([], tmp_path, None)
    clock[0] = 62
    assert probe.sample({})["cpu"] is None
    with ExitStack() as stack:
        probe.start(stack)
        assert failed.wait(4)
        assert probe.sample({})["cpu"] is None
        clock[0] = 64
        assert tick.wait(4)
    assert probe.stop.is_set()
    clock[0] = 65
    budget = probe.sample({})
    assert budget["cpu"] == 24
    assert budget["cpu_sample_at"] == 64
    clock[0] = 129
    assert probe.sample({})["cpu"] is None
    probe.latest = (129.0, 31.0, 51.0)
    assert probe.sample({})["cpu"] == 31
