from .cache_guard import verify_no_cache

"""Fail a cohort before advancing if a result or lease is missing."""

import json
from collections import Counter, defaultdict
from pathlib import Path
import hashlib
from .policy import HEAVY
from .adaptive import estimates
from .host import HostCapacity


def validate(out, devices, inputs, finished):
    from .hardware import VIDEO_STAGES

    expected = set(inputs)
    mode = "U1"
    if set(finished) != expected:
        raise RuntimeError("Incomplete job set")
    live = {}
    counts = defaultdict(Counter)
    totals = Counter()
    borrowed = 0
    costs = {}
    for line in (out / "events.jsonl").open():
        e = json.loads(line)
        if e["event"] == "profile":
            costs = estimates(HostCapacity(**e["host_capacity"]))
        if e["event"] not in ("grant", "release"):
            continue
        job, gpu, role = e["job"], e["gpu"], e["role"]
        if e["event"] == "release":
            if live.pop(job) != (gpu, role, e["lease"]):
                raise RuntimeError("Stale release")
            continue
        if job in live or job not in expected:
            raise RuntimeError("Unexpected job grant")
        live[job] = gpu, role, e["lease"]
        counts[job][role] += 1
        if not (
            e["core_free"] >= costs[role] == e["core_cost"]
            and e["core_free"]
            <= e["core_ceiling"]
            - max(e["core_reserved"], e["core_measured"] + e["core_warming"])
            + 1e-6
        ):
            raise RuntimeError("CPU reservation overflow")
        if gpu == "cpu":
            if role not in ("cpu", "cpu_verification", "cpu_retrieval", "prepare"):
                raise RuntimeError("Unexpected CPU grant")
            continue
        if int(gpu) not in devices:
            raise RuntimeError("Invalid GPU binding")
        cross = False
        if e["borrowed"]:
            raise RuntimeError("Broken group isolation")
        borrowed += int(cross)
        totals[gpu] += 1
        roles = Counter(r for g, r, _ in live.values() if g == gpu and r in HEAVY)
        if sum(roles.values()) > 7 or any(
            n > (4 if r == "training" else 2) for r, n in roles.items()
        ):
            raise RuntimeError("Concurrency bound exceeded")
    if live or set(totals) != set(map(str, devices)):
        raise RuntimeError("Unreleased stage or unused device")
    metrics = {}
    for job in sorted(expected):
        folder = out / job
        verify_no_cache(folder)
        info = json.loads((folder / "ooosplat-result.json").read_bytes())
        if info["inputImages"] != 600 or info["registeredImages"] < 2:
            raise RuntimeError("Unexpected reconstruction input or registration")
        for stage in VIDEO_STAGES:
            if not counts[job][stage]:
                raise RuntimeError("Missing stage " + stage)
        for name in ("model.sog", "model.ply", "trajectory_color.mp4"):
            if (folder / "results" / name).stat().st_size < 1024:
                raise RuntimeError("Incomplete artifact")
        metrics[job] = {
            k: info[k] for k in ("inputImages", "registeredImages", "splatCount", "points3d")
        }
    with (out / "verified.json").open("x") as stream:
        json.dump(
            dict(policy=mode, jobs=metrics, grants=totals, borrowed=borrowed),
            stream,
            indent=2,
        )


def cohort(manifest, count):
    inputs = {}
    for key, record in json.loads(manifest.read_text()).items():
        if not key.isdigit() or int(key) >= 1000:
            raise ValueError("Expected a numeric media key under 1000")
        path = Path(record["path"]).resolve(strict=True)
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != record["sha256"]:
                raise ValueError("Changed benchmark video")
        inputs[key] = path
    if len(inputs) != 2:
        raise ValueError("Expected two benchmark inputs")
    return {
        str(int(key) + 1000 * i): path for i in range(4 * count) for key, path in inputs.items()
    }
