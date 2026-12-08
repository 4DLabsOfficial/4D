#!/usr/bin/env python3
"""Recapture-only engine entrypoint; leaves ordinary generation unchanged.

The pinned Linux runtime can corrupt its vocabulary index with the automatic
indexing thread pool on this A100 host. Serialize the CPU index/retrieval work,
not CUDA SIFT/matching. Image lists, candidate counts and geometric verification
remain the upstream Reshoot v2 algorithm. Install as the private `colmap` link.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import ooosplat_engine


def use_gpu_ba(args: list[str], environment: dict[str, str]) -> bool:
    profile = environment.get("SPLATCAPTURE_RECAPTURE_GPU_BA")
    if profile is None:
        return False
    if profile != "upstream-060-v1":
        raise ValueError("Unknown recapture BA profile")
    if (
        not args
        or args[0] != "mapper"
        or any(a in {"-h", "--help", "--version"} for a in args)
    ):
        return False
    if environment.get("OOOSPLAT_COLMAP_BACKEND") != "ooosplat-060":
        raise ValueError("Recapture GPU BA requires the pinned official0.6 backend")
    gpu = environment.get("GPU")
    if (
        gpu not in {str(i) for i in range(8)}
        or environment.get("CUDA_VISIBLE_DEVICES") != gpu
    ):
        raise ValueError("Recapture GPU BA must use its existing single GPU0-7 lease")
    return True


def retrieval_arguments(args: list[str]) -> list[str]:
    if not args:
        return args.copy()
    flag = {
        "vocab_tree_matcher": "--VocabTreeMatching.num_threads",
        "vocab_tree_retriever": "--num_threads",
    }.get(args[0])
    if flag is None or any(a in {"--help", "-h", "--version"} for a in args):
        return args.copy()
    result = []
    index = 0
    while index < len(args):
        item, equals, _ = args[index].partition("=")
        if item == flag:
            if not equals and (
                index + 1 == len(args) or args[index + 1].startswith("--")
            ):
                raise ValueError("missing native retrieval thread count")
            index += 1 if equals else 2
        else:
            result.append(args[index])
            index += 1
    return result + [flag, "1"]


def main():
    # Shell launchers expose the Python filename, unlike basename-preserving
    # symlinks. Preserve the engine dispatch identity explicitly.
    sys.argv[0] = "colmap"
    original = sys.argv[1:]
    if original[:1] == ["--uncached-engine"]:
        sys.argv[1:] = original[1:]
        ooosplat_engine.main()
        return
    effective = retrieval_arguments(original)
    if os.environ.get("SPLAT_RUNTIME_SFM_THREADS") == "auto":
        from ooosplat_cpu_budget import arguments
        effective = arguments(original, os.environ)
    if effective != original and os.environ.get("SPLAT_RUNTIME_SFM_THREADS") != "auto":
        print(
            "[SplatCapture recapture] native vocabulary CPU indexing threads=1; "
            "candidate lists/counts and CUDA matching unchanged",
            file=sys.stderr,
            flush=True,
        )
    sys.argv[1:] = effective
    if use_gpu_ba(effective, dict(os.environ)):
        from ooosplat_060_ba import run

        configuration = ooosplat_engine.verify_colmap(
            ooosplat_engine.colmap_configuration(dict(os.environ))
        )
        # Reuse the already-shipped official threshold + execution-probe solver
        # selector. All input/fixed-frame/refinement/tolerance/iteration flags
        # remain intact; only the global BA backend can change.
        from ooosplat_matching import option_value

        # The ordinary two-level pipeline supplies OOOSPLAT_BA_DATABASE, but
        # upstream Reshoot invokes the engine directly with --database_path.
        # Bind BA to that same job DB instead of relying on an ambient variable.
        database = Path(option_value(effective, "--database_path"))
        run([configuration["binary"], *effective], database=database)
        return
    from recapture_retrieval_cache import run_cached

    cached = run_cached(effective, dict(os.environ))
    if cached is not None:
        raise SystemExit(cached)
    ooosplat_engine.main()


if __name__ == "__main__":
    main()
