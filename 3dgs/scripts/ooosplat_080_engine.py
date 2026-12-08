#!/usr/bin/env python3
"""Isolated 0.8 engine bridge: GPU confinement and an explicit SfM A/B profile.

No two-level map, image_registrator, LightGlue rescue, pixel changes, or relaxed
geometry. The optional 1e-6 mapper tolerance is Nerfstudio's COLMAP setting.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

PROFILES = {"upstream080", "nerfstudio080", "nerfstudio080-guided"}
GPU_FLAGS = {"--SiftExtraction.gpu_index", "--FeatureExtraction.gpu_index",
             "--SiftMatching.gpu_index", "--FeatureMatching.gpu_index",
             "--Mapper.ba_gpu_index", "--BundleAdjustmentCaspar.gpu_index"}


def replace_options(args: list[str], options: dict[str, str]) -> list[str]:
    result, index = [], 0
    while index < len(args):
        key, separator, _ = args[index].partition("=")
        if key in options:
            if not separator and (index + 1 >= len(args) or args[index + 1].startswith("--")):
                raise ValueError(f"Missing option value: {key}")
            index += 1 if separator else 2
        else:
            result.append(args[index])
            index += 1
    for key, value in options.items():
        result += [key, value]
    return result


def colmap_arguments(args: list[str], profile: str) -> list[str]:
    if profile not in PROFILES:
        raise ValueError("Unknown explicit SfM experiment profile")
    if not args or any(arg in {"-h", "--help", "--version"} for arg in args):
        return args.copy()
    # NVIDIA discovery reports physical IDs; CUDA exposes exactly one leased
    # physical card as local index zero. Never add/use a second card here.
    present = {value.partition("=")[0] for value in args}
    overrides = {key: "0" for key in GPU_FLAGS & present}
    if args[0] == "mapper":
        overrides["--Mapper.num_threads"] = "8"  # same online resource budget
        if profile in {"nerfstudio080", "nerfstudio080-guided"}:
            overrides["--Mapper.ba_global_function_tolerance"] = "1e-6"
    if args[0] in {"sequential_matcher", "exhaustive_matcher", "vocab_tree_matcher", "matches_importer"}:
        overrides["--FeatureMatching.num_threads"] = "32"
        overrides["--TwoViewGeometry.random_seed"] = "42"
        if profile == "nerfstudio080-guided":
            # Official COLMAP option: use the verified two-view geometry to
            # find additional correspondences. A separate A/B profile, never
            # silently enabled in the reference profile or in production.
            overrides["--FeatureMatching.guided_matching"] = "1"
    # FeatureMatching.num_threads does NOT bound FAISS indexing/query threads.
    # The upstream -1 creates a host-sized pool despite our 24-core cgroup.
    # Keep every candidate, loop and geometric threshold; bound concurrency only.
    if args[0] == "sequential_matcher":
        overrides["--SequentialMatching.num_threads"] = "8"
    elif args[0] == "vocab_tree_matcher":
        overrides["--VocabTreeMatching.num_threads"] = "8"
    return replace_options(args, overrides)


def brush_arguments(args: list[str]) -> list[str]:
    if any(arg in {"-h", "--help", "--version"} for arg in args):
        return args.copy()
    # Controlled SfM experiment, NOT a claim that v0.8's pixel/track budget is
    # the fixed online 1M preset. Preserve online training for a useful control.
    return replace_options(args, {"--total-train-iters": "15000",
                                 "--max-resolution": "1920", "--max-splats": "1000000"})


FATAL_MARKERS = ("corrupted size vs. prev_size", "double free or corruption",
                 "malloc(): memory corruption", "malloc(): corrupted", "*** Aborted at ",
                 "Bad memory unallocation!", "OpenBLAS : Program is Terminated")


def guarded_colmap(command, environment, *, audit=None):
    """A native SIGABRT handler can deadlock: a fatal line is NOT healthy work.

    Never infer failure from silence or low utilization. Only explicit native
    allocator/abort output ends this attempt, keeping all files for diagnosis.
    """
    started = time.monotonic()
    child = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1, start_new_session=True)
    fatal = None

    def terminate():
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=5)

    def cancel(signum, _frame):
        terminate()
        raise SystemExit(128 + signum)

    previous = {sig: signal.signal(sig, cancel) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        for line in child.stdout:
            print(line.rstrip("\r\n"), flush=True)
            if any(marker in line for marker in FATAL_MARKERS):
                fatal = line.strip()[:2000]
                terminate()
                break
        code = child.wait()
        reported = 134 if fatal else (128 - code if code < 0 else code)
        if audit is not None:
            with Path(audit).open("a") as stream:
                stream.write(json.dumps({"kind": "native_exit", "time": time.time(),
                    "engine": "colmap", "effective_arguments": command[1:],
                    "physical_gpu": environment.get("GPU"),
                    "native_pid": child.pid, "child_exit_code": code, "reported_exit_code": reported,
                    "elapsed_seconds": time.monotonic() - started, "fatal_output": fatal}) + "\n")
        return reported
    finally:
        terminate()
        child.stdout.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main() -> None:
    gpu = int(os.environ["GPU"])
    if gpu not in range(8) or os.environ.get("CUDA_VISIBLE_DEVICES") != str(gpu):
        raise ValueError("One explicitly leased physical GPU0-7 is required")
    profile = os.environ["SPLATCAPTURE_080_SFM_PROFILE"]
    if profile not in PROFILES:
        raise ValueError("Unknown SfM profile")
    args = sys.argv[1:]
    engine = Path(sys.argv[0]).name
    effective = colmap_arguments(args, profile) if engine == "colmap" else brush_arguments(args)
    audit = Path(os.environ["SPLATCAPTURE_080_COMMAND_LOG"])
    with audit.open("a") as stream:
        stream.write(json.dumps({"time": time.time(), "pid": os.getpid(), "engine": engine,
            "physical_gpu": gpu, "profile": profile, "upstream_arguments": args,
            "effective_arguments": effective}, ensure_ascii=False) + "\n")
    if engine == "brush_app":
        # Reuse only the proven isolated Vulkan/Docker transport, not its SfM
        # routing or geometry overlays. Actual Brush binary is the SAME hash in
        # the official 0.6 and 0.8 manifests.
        from ooosplat_engine import main as transport
        sys.argv = [sys.argv[0], *effective]
        transport()
        return
    if engine != "colmap":
        raise ValueError("Unknown engine")
    from ooosplat_060_runtime import configuration
    from ooosplat_engine import verify_colmap
    config = verify_colmap(configuration(dict(os.environ)))
    environment = {k: v for k, v in os.environ.items()
                   if k.lower() not in {"http_proxy", "https_proxy", "all_proxy", "ld_preload"}}
    environment["LD_LIBRARY_PATH"] = config["library_path"]
    environment["MKL_NUM_THREADS"] = "1"
    raise SystemExit(guarded_colmap([config["binary"], *effective], environment, audit=audit))


if __name__ == "__main__":
    main()
