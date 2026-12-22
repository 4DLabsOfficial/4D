"""Explicit COLMAP candidate-pair selection; not an upstream OOOSplat default.

An absent profile leaves old/in-flight parents intact. Video order comes from
the upstream sequential command, never from guessing numeric image filenames.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import struct
from contextlib import closing
from pathlib import Path

MAIN_MAP_IMAGES = 250
MATCHING_PROFILE_VARIABLE = "OOOSPLAT_MATCHING_PROFILE"
MATCHING_PROFILE = "adaptive-candidates-v1"
DEFAULT_TREE = Path("/data1/3dgs/models/COLMAP/vocab_tree_faiss_flickr100K_words256K.bin")
DEFAULT_TREE_SHA256 = "96ca8ec8ea60b1f73465aaf2c401fd3b3ca75cdba2d3c50d6a2f6f760f275ddc"
MATCHERS = {"exhaustive_matcher", "sequential_matcher", "vocab_tree_matcher"}


def matching_configuration(environment: dict[str, str]) -> dict | None:
    profile = environment.get(MATCHING_PROFILE_VARIABLE)
    if profile is None:
        return None
    if profile != MATCHING_PROFILE:
        raise ValueError(f"unknown matching profile: {profile}")
    if environment.get("OOOSPLAT_COLMAP_BACKEND") not in {"native-success42", "ooosplat-060"}:
        raise ValueError("adaptive matching requires the pinned native COLMAP 4.2")
    mode = environment.get("OOOSPLAT_MATCHING_MODE", "auto")
    if mode not in {"auto", "exhaustive", "sequential", "vocab_tree"}:
        raise ValueError(f"unknown matching mode: {mode}")
    order = environment.get("OOOSPLAT_IMAGE_ORDER", "unknown")
    if order not in {"unknown", "filename"}:
        raise ValueError("image order must be explicitly unknown or filename")
    threshold = int(environment.get("OOOSPLAT_EXHAUSTIVE_MAX_IMAGES", str(MAIN_MAP_IMAGES)))
    if threshold < 2:
        raise ValueError("exhaustive matching threshold must be at least two images")
    tree = Path(environment.get("OOOSPLAT_VOCAB_TREE", str(DEFAULT_TREE)))
    checksum = environment.get("OOOSPLAT_VOCAB_TREE_SHA256")
    if checksum is None and tree == DEFAULT_TREE:
        checksum = DEFAULT_TREE_SHA256
    if checksum is not None and (
        len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum)
    ):
        raise ValueError("vocabulary tree checksum must be lowercase SHA256")
    return {
        "profile": profile,
        "mode": mode,
        "exhaustive_max_images": threshold,
        "threshold_source": "engineering selection, not an official COLMAP hard limit",
        "image_order": order,
        "vocab_tree_path": str(tree),
        "expected_vocab_tree_sha256": checksum,
        "retrieval_num_threads": 32,
        "vocab_num_images": 100,
        "sequential_overlap": "unchanged upstream (10)",
        "loop_detection": True,
        "loop_defaults": {"period": 10, "num_images": 50},
        "geometry_verification": "unchanged; candidate retrieval is not verification",
        "fallback": "none; dependency errors are visible, no silent exhaustive retry",
    }


def option_value(args: list[str], name: str) -> str:
    values = []
    for index, argument in enumerate(args):
        flag, equal, value = argument.partition("=")
        if flag == name:
            if not equal:
                if index + 1 >= len(args) or args[index + 1].startswith("--"):
                    raise ValueError(f"missing COLMAP option value: {name}")
                value = args[index + 1]
            values.append(value)
    if len(values) != 1 or not values[0]:
        raise ValueError(f"exactly one nonempty COLMAP option required: {name}")
    return values[0]


def prepared_image_count(database: Path) -> int:
    # Never connect to a nonexistent path in SQLite's default create/write mode.
    address = database.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(address, uri=True, timeout=5)) as connection:
        count = connection.execute("SELECT COUNT(*) FROM images").fetchone()[0]
    if count < 2:
        raise ValueError("matching requires at least two prepared COLMAP images")
    return count


def verify_vocabulary_tree(configuration: dict) -> dict:
    path = Path(configuration["vocab_tree_path"])
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12:
            raise ValueError("truncated vocabulary tree")
        version, dimensions, embedding = struct.unpack("<iii", header)
        if version not in {1, 2} or dimensions != 128 or embedding not in {32, 64}:
            raise ValueError("COLMAP 4.2 requires a FAISS SIFT vocabulary tree, not legacy FLANN")
        digest = hashlib.sha256(header)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    checksum = digest.hexdigest()
    expected = configuration["expected_vocab_tree_sha256"]
    if expected is not None and checksum != expected:
        raise ValueError("vocabulary tree differs from its verified checksum")
    return {"path": str(path.resolve()), "sha256": checksum, "format_version": version}


def replace_options(args: list[str], overrides: dict[str, str], *, remove_prefixes=()) -> list[str]:
    output = []
    index = 0
    while index < len(args):
        argument = args[index]
        flag, equal, _ = argument.partition("=")
        if flag in overrides or any(flag.startswith(prefix) for prefix in remove_prefixes):
            if not equal and (index + 1 >= len(args) or args[index + 1].startswith("--")):
                raise ValueError(f"missing COLMAP option value: {flag}")
            index += 1 if equal else 2
        else:
            output.append(argument)
            index += 1
    for flag, value in overrides.items():
        output.extend((flag, value))
    return output


def matching_arguments(
    args: list[str], environment: dict[str, str]
) -> tuple[list[str], dict | None]:
    # Upstream capability probes and custom bridge-pair imports must stay intact.
    if not args or args[0] not in MATCHERS or any(a in {"-h", "--help", "--version"} for a in args):
        return args.copy(), None
    config = matching_configuration(environment)
    if config is None:
        return args.copy(), None
    database = Path(option_value(args, "--database_path"))
    count = prepared_image_count(database)
    ordered = args[0] == "sequential_matcher" or config["image_order"] == "filename"
    selected = config["mode"]
    reason = "explicit experimental override"
    if selected == "auto":
        if ordered:
            selected = "sequential"
            reason = "upstream video sequence or explicitly declared photo order"
        elif count <= config["exhaustive_max_images"]:
            selected, reason = "exhaustive", "small unordered image collection"
        else:
            selected, reason = "vocab_tree", "large unordered image collection"
    if selected == "sequential" and not ordered:
        raise ValueError("sequential image matching requires explicit filename capture order")
    command = selected + "_matcher"
    output = args.copy()
    if output[0] != command:
        output = replace_options(
            output,
            {},
            remove_prefixes=(
                "--SequentialMatching.",
                "--ExhaustiveMatching.",
                "--VocabTreeMatching.",
            ),
        )
        output[0] = command
    tree = None
    if selected in {"sequential", "vocab_tree"}:
        tree = verify_vocabulary_tree(config)
        if selected == "sequential":
            overrides = {
                "--SequentialMatching.loop_detection": "1",
                "--SequentialMatching.vocab_tree_path": tree["path"],
                "--SequentialMatching.num_threads": str(config["retrieval_num_threads"]),
            }
            if args[0] != "sequential_matcher":
                overrides["--SequentialMatching.overlap"] = "10"
        else:
            overrides = {
                "--VocabTreeMatching.vocab_tree_path": tree["path"],
                "--VocabTreeMatching.num_images": str(config["vocab_num_images"]),
                "--VocabTreeMatching.num_threads": str(config["retrieval_num_threads"]),
            }
        output = replace_options(output, overrides)
    audit = {
        "profile": config["profile"],
        "upstream_command": args[0],
        "selected_command": command,
        "reason": reason,
        "database_path": str(database.resolve()),
        "prepared_images": count,
        "configuration": config,
        "vocabulary_tree": tree,
        "loop_detection": selected == "sequential",
        "candidate_pairs_exhaustive": selected == "exhaustive",
        "single_owned_gpu": True,
    }
    return output, audit


def record_matching_policy(audit: dict) -> None:
    path = Path(audit["database_path"]).parent / "splatcapture-matching.json"
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)
