"""Recheck a whole-job lease at GPU phase boundaries, not just before decoding.

Foreign programs do not use our locks. Never stop them or whitelist them by
name/size. Only compute PIDs in this exact systemd attempt's cgroup are ours.
"""
from __future__ import annotations

import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .runtime_resources import environment_slot, interruptible_wait, wait_record
from .stage4_resources import job_memory_floor, query_gpus

VARIABLE = "SPLAT_RUNTIME_GPU_GUARD"
PROFILE = "foreign-compute-free-v1"


def enabled(environment):
    value = environment.get(VARIABLE)
    if value is not None and value != PROFILE:
        raise ValueError("unknown runtime GPU guard")
    return value == PROFILE


def owned_cgroup(environment, *, proc=Path("/proc")):
    token = environment.get("STAGE4_ATTEMPT_TOKEN", "")
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("GPU phase guard requires its supervised attempt identity")
    marker = "gsplat-stage4-" + token + ".service"
    groups = []
    for line in (proc / "self/cgroup").read_text().splitlines():
        hierarchy, controllers, path = line.split(":", 2)
        parts = path.split("/")
        if marker in parts:
            # Include any sub-cgroups, but never trust / or the whole user.slice.
            root = "/".join(parts[:parts.index(marker) + 1])
            groups.append((hierarchy, controllers, root))
    if not groups:
        raise ValueError("GPU guard is outside its recorded systemd attempt")
    return groups


def owns_pid(pid, groups, *, proc=Path("/proc")):
    try:
        for line in (proc / str(pid) / "cgroup").read_text().splitlines():
            hierarchy, controllers, path = line.split(":", 2)
            if any(hierarchy == h and controllers == c and (path == root or path.startswith(root + "/"))
                   for h, c, root in groups):
                return True
    except (OSError, ValueError):
        pass  # Missing, unreadable or recycled PID is NOT trusted.
    return False


def blocked_reason(environment, groups):
    gpu = environment.get("GPU", "")
    if gpu not in {str(i) for i in range(8)} or environment.get("CUDA_VISIBLE_DEVICES") != gpu:
        raise ValueError("GPU phase guard requires the exact single physical GPU lease")
    try:
        devices = [d for d in query_gpus() if d.index == gpu]
        if len(devices) != 1:
            return "gpu_probe_unavailable"
        device = devices[0]
        foreign = sorted(pid for pid in device.pids if not owns_pid(pid, groups))
        if foreign:
            return "foreign_compute_pids=" + ",".join(map(str, foreign))
        # An owned parent can legitimately keep tensors on this card. Do not
        # demand the idle floor again in that case (it would wait for itself forever).
        if not device.pids and device.free_mib < job_memory_floor(environment):
            return "insufficient_idle_gpu_memory"
        return None
    except Exception:
        return "gpu_probe_unavailable"  # Fail closed, including NVML timeouts.


def wait_for_gpu(environment=None, *, poll_seconds=5.0):
    environment = os.environ if environment is None else environment
    if not enabled(environment):
        return
    groups = owned_cgroup(environment)
    token = uuid.uuid4().hex
    database = environment.get("SPLAT_RUNTIME_TIMING_DB")
    job = environment.get("JOB_ID", "private")
    waiting = False
    next_message = 0.0
    try:
        with interruptible_wait():
            while reason := blocked_reason(environment, groups):
                if not waiting:
                    wait_record(database, job, token, "gpu", finish=False)
                    waiting = True
                if time.monotonic() >= next_message:
                    print("[SplatCapture resources] waiting for exclusive GPU "
                          + environment["GPU"] + ": " + reason, flush=True)
                    next_message = time.monotonic() + 60
                time.sleep(poll_seconds)
    finally:
        if waiting:
            wait_record(database, job, token, "gpu", finish=True)


@contextmanager
def gpu_sfm_slot(environment):
    """Release CPU admission again if a foreign PID won its admission race."""
    while True:
        wait_for_gpu(environment)
        with environment_slot(environment, "sfm"):
            if enabled(environment) and blocked_reason(environment, owned_cgroup(environment)):
                continue  # Exit/close the CPU slot before waiting for the GPU.
            yield
            return
