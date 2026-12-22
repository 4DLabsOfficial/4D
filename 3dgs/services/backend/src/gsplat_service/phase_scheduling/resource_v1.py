"""Versioned cgroup v2 accounting for the private C and D7 benchmarks."""

import hashlib
import json
import time
from pathlib import Path

VERSION = "4090-pressure/1.1.0"
PERIOD = 1.0
MIB = 1 << 20
IO_KEYS = ("rbytes", "wbytes", "rios", "wios")
RATES = ("read_mib_s", "write_mib_s", "read_iops", "write_iops")


def fields(path):
    return {k: int(v) for k, v in map(str.split, path.read_text().splitlines())}


def memory(group):
    current = int((group / "memory.current").read_text())
    stat = fields(group / "memory.stat")
    # Linux includes tmpfs/shared pages in file. They are not disk cache.
    cache = stat["file"] - stat["shmem"]
    if not 0 <= cache <= current:
        raise ValueError("Inconsistent file and memory counters")
    return dict(
        total=current,
        file=stat["file"],
        shmem=stat["shmem"],
        file_cache=cache,
        without_file_cache=current - cache,
        anon=stat["anon"],
        kernel=stat.get("kernel"),
        swap=int((group / "memory.swap.current").read_text()),
    )


def devices(group):
    result = {}
    for line in (group / "io.stat").read_text().splitlines():
        if not line.strip():
            continue
        device, *values = line.split()
        counters = dict(item.split("=", 1) for item in values)
        result[device] = {k: int(counters[k]) for k in IO_KEYS}
    return result


def stall(group):
    for line in (group / "io.pressure").read_text().splitlines():
        tag, *values = line.split()
        if tag == "some":
            return int(dict(item.split("=", 1) for item in values)["total"])
    raise ValueError("Missing IO PSI")


def rates(old, new, seconds):
    if old is None or seconds <= 0 or not old.keys() <= new.keys():
        return None
    # The first IO on a device creates its counter in this persistent cgroup.
    delta = [sum(row[k] - old.get(dev, {}).get(k, 0) for dev, row in new.items()) for k in IO_KEYS]
    if any(row[k] < old[dev][k] for dev, row in new.items() if dev in old for k in IO_KEYS):
        return None
    return {
        name: value / seconds / scale for name, value, scale in zip(RATES, delta, (MIB, MIB, 1, 1))
    }


def manifest(group, cards):
    root = Path(__file__).resolve().parent
    sources = sorted(p.name for p in root.glob("*.py")) + ["sm.cpp"]
    return dict(
        version=VERSION,
        target_interval_s=PERIOD,
        group=str(group),
        cpu_memory_io_scope="benchmark cgroup including monitors, excluding separate containers",
        gpu_scope="whole board",
        sm_source="CUPTI",
        gpu_ids=cards,
        memory_definition="memory.current - (file - shmem)",
        sha256={p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in sources},
    )


class Sampler:
    def __init__(self, group):
        self.group = group
        self.previous = None

    def sample(self, now=None):
        now = time.monotonic() if now is None else now
        previous = self.previous
        seconds = now - previous["time"] if previous else None
        if seconds is not None and seconds <= 0:
            raise ValueError("Non-monotonic sample")
        row = dict(monitor_version=VERSION, interval_s=seconds, sample_errors={})
        for name, reader in (
            ("memory_bytes", memory),
            ("io_devices", devices),
            ("io_some_us", stall),
            ("cpu_us", lambda g: fields(g / "cpu.stat")["usage_usec"]),
        ):
            try:
                row[name] = reader(self.group)
            except (OSError, KeyError, ValueError) as exc:
                row[name] = None
                row["sample_errors"][name] = type(exc).__name__
        ram = row["memory_bytes"]
        for alias, key in (
            ("memory_mib", "total"),
            ("anon_mib", "anon"),
            ("file_cache_mib", "file_cache"),
            ("without_file_cache_mib", "without_file_cache"),
        ):
            row[alias] = ram[key] / MIB if ram else None
        row["io_rates"] = None
        if previous and row["io_devices"] is not None:
            row["io_rates"] = rates(previous["io_devices"], row["io_devices"], seconds)
            if row["io_rates"] is None:
                row["sample_errors"]["io_rates"] = "counter gap or reset"
        for src, dst, scale in (("cpu_us", "cpu_cores", 1), ("io_some_us", "io_stall_pct", 100)):
            row[dst] = None
            if previous and row[src] is not None and previous[src] is not None:
                delta = row[src] - previous[src]
                if delta >= 0:
                    row[dst] = scale * delta / (seconds * 1e6)
                else:
                    row["sample_errors"][dst] = "counter reset"
        self.previous = dict(time=now, **row)
        return row

    def prime(self, out, cards):
        snapshot = self.sample()
        if snapshot["sample_errors"]:
            raise RuntimeError(f"Resource preflight failed: {snapshot['sample_errors']}")
        with (out / "monitor.json").open("x") as stream:
            json.dump(dict(manifest(self.group, cards), baseline=snapshot), stream, indent=2)
