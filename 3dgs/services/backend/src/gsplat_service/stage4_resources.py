"""Read-only CUDA admission checks. Foreign applications are never stopped."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .stage4_policy import EXCLUDED_GPU_KEYS
else:
    from stage4_policy import EXCLUDED_GPU_KEYS


@dataclass(frozen=True)
class GPUState:
    index: str
    uuid: str
    free_mib: int
    pids: frozenset[int]


def process_fingerprint(pid: int) -> dict:
    if pid < 1:
        raise ValueError("invalid resident process pid")
    root = Path(f"/proc/{pid}")
    # comm can contain spaces/parentheses; starttime is field22 after the last ')'.
    stat = (root / "stat").read_text().rsplit(")", 1)[1].split()
    return {
        "start_ticks": int(stat[19]),
        "command_sha256": hashlib.sha256((root / "cmdline").read_bytes()).hexdigest(),
    }


def verified_shared_pids(configuration: str) -> frozenset[int]:
    spec = json.loads(configuration)
    result = set()
    for key, expected in spec.items():
        pid = int(key)
        try:
            if process_fingerprint(pid) == expected:
                result.add(pid)
        except (FileNotFoundError, ProcessLookupError):
            pass  # Never trust a recycled/missing PID.
    return frozenset(result)


def query_gpus() -> list[GPUState]:
    def query(arguments):
        result = subprocess.run(
            ["nvidia-smi", *arguments, "--format=csv,noheader,nounits"],
            check=True, text=True, capture_output=True, timeout=15,
        )
        return list(csv.reader(io.StringIO(result.stdout), skipinitialspace=True))
    devices = query(["--query-gpu=index,uuid,memory.free"])
    processes = query(["--query-compute-apps=gpu_uuid,pid"])
    by_uuid: dict[str, set[int]] = {}
    for identifier, pid in processes:
        by_uuid.setdefault(identifier.strip(), set()).add(int(pid))
    return [
        GPUState(index.strip(), identifier.strip(), int(free),
                 frozenset(by_uuid.get(identifier.strip(), ())))
        for index, identifier, free in devices
    ]


def job_memory_floor(environment):
    """Use the coordinator's per-host admission limit in isolated task units."""
    value = int(environment.get("GSPLAT_STAGE4_MIN_FREE_GPU_MIB", "32768"))
    if value < 1024:
        raise ValueError("Invalid whole-job GPU free memory requirement")
    return value


def unavailable_gpus(
    devices: list[GPUState], requested: set[str], *,
    min_free_mib: int = 32768, explicitly_shared_pids: frozenset[int] = frozenset(),
) -> set[str]:
    """No utilization heuristic. Missing devices and unknown processes block.

    Explicit PID exceptions are short-lived experiment configuration, not an
    automatic rule based on process size/name. Leased devices remain excluded
    by SchedulerStore regardless of this function's return value.
    """
    if min_free_mib < 0:
        raise ValueError("invalid free-memory threshold")
    indexed = {key: device for device in devices for key in (device.index, device.uuid)}
    return {
        key for key in requested
        if key not in indexed or key in EXCLUDED_GPU_KEYS
        or indexed[key].index in EXCLUDED_GPU_KEYS or indexed[key].uuid in EXCLUDED_GPU_KEYS
        or indexed[key].free_mib < min_free_mib
        or bool(indexed[key].pids - explicitly_shared_pids)
    }
