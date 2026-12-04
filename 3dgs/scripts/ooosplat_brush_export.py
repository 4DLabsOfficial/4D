"""Explicit export-only engine override; original upstream runtime stays pinned."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path

PROFILE = "bounded-export-65536-v1"
VARIABLE = "OOOSPLAT_BRUSH_EXPORT_PROFILE"
UPSTREAM = "866a7d65b4d6a591ba0d52a88f8b20ea3465c1e5"
RUNTIME_ROOT = Path("/data1/3dgs/toolchains")


def capture_process(command, environment, on_child):
    """Preserve both native log streams, retaining only a bounded error tail."""
    child = subprocess.Popen(
        command,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        bufsize=1,
    )
    on_child(child)
    tail = deque(maxlen=400)

    def forward(source, target):
        for line in source:
            tail.append(line)
            target.write(line)
            target.flush()

    workers = [
        threading.Thread(target=forward, args=(child.stdout, sys.stdout), daemon=True),
        threading.Thread(target=forward, args=(child.stderr, sys.stderr), daemon=True),
    ]
    for worker in workers:
        worker.start()
    code = child.wait()
    for worker in workers:
        worker.join(5)
    return code, "".join(tail)


def retry_final_export(code, tail, args, attempt):
    if code <= 0 or attempt != 0 or "--total-train-iters" not in args:
        return False
    iterations = args[args.index("--total-train-iters") + 1]
    return ("out of memory" in tail.lower() or "outofmemory" in tail.lower()) and (
        f"Export started: iteration {iterations}," in tail
    )


def configuration(environment):
    profile = environment.get(VARIABLE)
    if profile is None:
        return None
    if profile != PROFILE:
        raise ValueError("Unknown explicit Brush export profile")
    if environment.get("OOOSPLAT_COLMAP_BACKEND") != "ooosplat-060":
        raise ValueError(
            "Export-only patch requires the verified upstream training runtime"
        )
    manifest = Path(environment["OOOSPLAT_BRUSH_EXPORT_MANIFEST"])
    expected = environment["OOOSPLAT_BRUSH_EXPORT_MANIFEST_SHA256"]
    if (
        manifest.is_symlink()
        or hashlib.sha256(manifest.read_bytes()).hexdigest() != expected
    ):
        raise ValueError(
            "Brush export engine manifest differs from deployment identity"
        )
    receipt = json.loads(manifest.read_text())
    patch = (
        Path(__file__).resolve().parents[1] / "patches/ooobrush-bounded-export.patch"
    )
    if (
        receipt["profile"] != PROFILE
        or receipt["upstream_commit"] != UPSTREAM
        or receipt["patch_sha256"] != hashlib.sha256(patch.read_bytes()).hexdigest()
        or receipt["training_algorithm_changed"] is not False
        or receipt["export_chunk_splats"] != 65536
    ):
        raise ValueError("Unexpected Brush export build provenance")
    binary = Path(receipt["binary"]).resolve(strict=True)
    allowed = RUNTIME_ROOT.resolve()
    if (
        not binary.is_relative_to(allowed)
        or hashlib.sha256(binary.read_bytes()).hexdigest() != receipt["sha256"]
    ):
        raise ValueError(
            "Brush export executable differs from the verified side-by-side build"
        )
    return {
        "profile": PROFILE,
        "binary": str(binary),
        "sha256": receipt["sha256"],
        "upstream_commit": UPSTREAM,
        "patch_sha256": receipt["patch_sha256"],
        "export_chunk_splats": 65536,
        "training_algorithm_changed": False,
    }
