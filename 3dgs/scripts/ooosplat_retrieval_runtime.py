"""Pinned thread-safe COLMAP 4.2 FAISS execution, without changing retrieval.

The bundled 4.2.1 runtime's static BLAS corrupts memory under automatic FAISS
threads. Use the previously verified native 4.2 build for retrieval commands;
ordinary exhaustive matching, feature extraction and GPU BA remain 4.2.1.
"""
from __future__ import annotations

PROFILE_VARIABLE = "OOOSPLAT_RETRIEVAL_RUNTIME"
PROFILE = "native42-parallel-v1"
COMMANDS = {"vocab_tree_retriever", "vocab_tree_matcher", "sequential_matcher"}


def select(command, environment):
    profile = environment.get(PROFILE_VARIABLE)
    if profile is None and environment.get("SPLAT_RUNTIME_SFM_THREADS") == "auto":
        profile = PROFILE
    if profile is None or len(command) < 2 or command[1] not in COMMANDS:
        return command.copy(), environment.copy(), None
    if profile != PROFILE:
        raise ValueError("unknown verified retrieval runtime")
    if any(a in {"-h", "--help", "--version"} for a in command[2:]):
        return command.copy(), environment.copy(), None
    from ooosplat_cpu_budget import native_command, native_environment
    from ooosplat_engine import colmap_configuration, verify_colmap

    if environment.get("OOOSPLAT_COLMAP_BACKEND") != "ooosplat-060":
        raise ValueError("parallel retrieval requires the pinned ordinary engine recipe")
    config = colmap_configuration({**environment, "OOOSPLAT_COLMAP_BACKEND": "native-success42"})
    verify_colmap(config)
    selected = native_environment(environment)
    selected["LD_LIBRARY_PATH"] = config["library_path"]
    selected.pop("LD_PRELOAD", None)
    argv = native_command([config["binary"], *command[1:]], selected)
    audit = {"profile": profile, "binary_sha256": config["sha256"],
             "method": command[1], "thread_policy": selected.get("SPLAT_RUNTIME_SFM_THREADS"),
             "candidate_parameters_unchanged": True}
    import json
    import os
    from pathlib import Path

    from ooosplat_matching import option_value
    database = Path(option_value(argv[1:], "--database_path")).resolve(strict=True)
    path = database.parent / "splatcapture-retrieval-runtime.json"
    rows = json.loads(path.read_text()) if path.exists() else []
    rows.append({**audit, "effective_arguments": argv})
    pending = path.with_name(path.name + f".{os.getpid()}.pending")
    pending.write_text(json.dumps(rows, indent=2) + "\n")
    pending.replace(path)
    return argv, selected, audit
