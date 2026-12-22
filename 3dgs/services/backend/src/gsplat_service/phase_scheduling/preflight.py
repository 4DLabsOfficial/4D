"""Offline checks for the host phase controller. No device leases or CUDA work."""

import argparse
import csv
import json
import os
import subprocess
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .hardware import DEFAULT_ALLOWED, Device, Inventory, validate_devices, validate_unified
from .host import HostCapacity, detect_capacity, hierarchy, memory_limits
from .node import NodeScheduler


@dataclass(frozen=True)
class Layout:
    monitors: tuple[int, ...]
    workers: tuple[int, ...]
    preparations: int
    threads: int
    cpu_slots: int
    host: HostCapacity | None = None
    inventory: Inventory | None = None


def cpu_layout(
    allowed: set[int], cpu_root: Path = Path("/sys/devices/system/cpu"), *, compact: bool = False
) -> Layout:
    """Reserve full physical cores only from this process's allowed CPU set."""
    groups: dict[tuple[str, str], list[int]] = {}
    for cpu in sorted(allowed):
        root = cpu_root / f"cpu{cpu}" / "topology"
        package = (root / "physical_package_id").read_text().strip()
        core = (root / "core_id").read_text().strip()
        groups.setdefault((package, core), []).append(cpu)
    if not compact and len(groups) < 4:
        raise ValueError("Need at least four physical cores with visible CPU topology")
    cores = list(groups.values())
    if compact:
        # On an asymmetric cpuset, avoid reserving a wide SMT group unnecessarily.
        cores.sort(key=len)
    reserved = 2 if len(cores) >= 12 else 1
    monitors = tuple(sorted(i for group in cores[:reserved] for i in group))
    workers = tuple(sorted(allowed.difference(monitors)))
    count = len(workers)
    if not monitors or count < 2:
        raise ValueError("Need an isolated monitoring core and at least two worker CPUs")
    return Layout(
        monitors,
        workers,
        min(8, max(1, count // 16)),
        min(24, max(1, count // 2)),
        min(12, max(1, count // 10)),
    )


def discover(devices: list[int], allowed: tuple[int, ...] = DEFAULT_ALLOWED) -> Inventory:
    """Query only permitted physical IDs. Do not start a CUDA context."""
    validate_unified(devices, allowed)
    rows = subprocess.check_output(
        [
            "nvidia-smi",
            "-i",
            ",".join(map(str, devices)),
            "--query-gpu=index,uuid,name,memory.total",
            "--format=csv,noheader,nounits",
        ],
        text=True,
        timeout=8,
    )
    cards = [
        Device(int(idx), uid.strip(), name.strip(), int(total))
        for idx, uid, name, total in csv.reader(rows.splitlines(), skipinitialspace=True)
    ]
    by_id = {card.index: card for card in cards}
    if len(cards) != len(devices) or set(by_id) != set(devices):
        raise ValueError("GPU discovery mismatch")
    return Inventory(tuple(by_id[idx] for idx in devices), allowed)


def check_host(
    mode: str, devices: list[int], *, allowed: tuple[int, ...] = DEFAULT_ALLOWED
) -> Layout:
    if mode == "U1":
        validate_unified(devices, allowed)
    else:
        validate_devices(devices, allowed)
    layout = cpu_layout(set(os.sched_getaffinity(0)), compact=mode == "U1")
    if mode in ("M4", "U1"):
        host = detect_capacity(len(layout.workers), layout.threads)
        inventory = discover(devices, allowed) if mode == "U1" else None
        plan = NodeScheduler(mode, devices, host=host, inventory=inventory)
        if inventory:
            plan.submit_video("preflight")
        _, free = memory_limits(Path("/proc"), hierarchy())
        if free < host.ram_floor:
            raise RuntimeError(f"Insufficient memory headroom for {mode}")
        return replace(
            layout,
            host=host,
            preparations=host.preparations,
            threads=host.threads,
            inventory=inventory,
        )
    NodeScheduler(mode, devices, workers=len(layout.workers))
    mem = Path("/proc/meminfo").read_text().splitlines()
    available = next(int(line.split()[1]) for line in mem if line.startswith("MemAvailable:"))
    if available < 64 * 2**20:
        raise RuntimeError("Host below the 64 GiB admission floor")
    return layout


def build_sampler(cuda: Path, output: Path) -> None:
    """Build only as an unprivileged user, outside the API/worker service."""
    cupti = cuda / "extras/CUPTI"
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    if not (cupti / "samples/pm_sampling/pm_sampling.h").is_file():
        raise FileNotFoundError("Install the CUDA Toolkit with CUPTI PM sampling headers")
    paths = [
        cuda / "include",
        cupti / "include",
        cupti / "samples/common",
        cupti / "samples/pm_sampling",
    ]
    subprocess.run(
        [
            "g++",
            "-O2",
            "-std=c++17",
            *(f"-I{p}" for p in paths),
            str(Path(__file__).with_name("sm.cpp")),
            f"-L{cupti}/lib64",
            f"-L{cuda}/lib64/stubs",
            "-lcupti",
            "-lcuda",
            "-o",
            str(output),
        ],
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--gpus", required=True)
    parser.add_argument("--allow-gpus", default="0,1,2,3", help="Operator policy, not job input")
    parser.add_argument("--cuda", type=Path, default=Path("/usr/local/cuda"))
    parser.add_argument("--build", type=Path)
    args = parser.parse_args()
    ids = [int(text) for text in args.gpus.split(",")]
    layout = check_host(args.mode, ids, allowed=tuple(map(int, args.allow_gpus.split(","))))
    if args.build:
        build_sampler(args.cuda.resolve(), args.build)
    data = asdict(layout)
    if layout.inventory is None:
        data.pop("inventory")
    print(json.dumps(data, default=sorted))
