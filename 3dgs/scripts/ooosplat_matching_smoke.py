"""CPU-only native compatibility smoke on real feature copies, not a benchmark.

No GPU allocation, no App admissions, no writes to the reference database.
This does NOT prove full-scene registration, GPU speed or rendered quality.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

from ooosplat_engine import (
    BACKEND_VARIABLE,
    SFM_PROFILE,
    SFM_PROFILE_VARIABLE,
    colmap_configuration,
    colmap_sfm_arguments,
    verify_colmap,
)
from ooosplat_matching import (
    MATCHING_PROFILE,
    MATCHING_PROFILE_VARIABLE,
    matching_arguments,
    record_matching_policy,
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prepare(reference: Path, target: Path, count: int) -> None:
    if target.exists():
        raise FileExistsError("smoke must not overwrite an existing database")
    with (
        closing(sqlite3.connect(reference.as_uri() + "?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(target)) as copy,
    ):
        source.backup(copy)
        ids = [
            row[0]
            for row in copy.execute("SELECT image_id FROM images ORDER BY name LIMIT ?", (count,))
        ]
        if len(ids) != count:
            raise ValueError("reference contains fewer images than requested")
        placeholders = ",".join("?" for _ in ids)
        for table in ("images", "keypoints", "descriptors"):
            copy.execute(f"DELETE FROM {table} WHERE image_id NOT IN ({placeholders})", ids)
        # This pinned COLMAP 4.2 stores rig-aware priors by corr_data_id,
        # not the legacy image_id column. Prune only this isolated test copy.
        copy.execute(f"DELETE FROM pose_priors WHERE corr_data_id NOT IN ({placeholders})", ids)
        copy.execute(f"DELETE FROM frame_data WHERE data_id NOT IN ({placeholders})", ids)
        copy.execute("DELETE FROM frames WHERE frame_id NOT IN (SELECT frame_id FROM frame_data)")
        copy.execute("DELETE FROM matches")
        copy.execute("DELETE FROM two_view_geometries")
        copy.commit()


def graph(database: Path) -> dict:
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        ids = {row[0] for row in connection.execute("SELECT image_id FROM images")}
        neighbors = {i: set() for i in ids}
        pairs = connection.execute(
            "SELECT pair_id,rows FROM two_view_geometries WHERE rows > 0"
        ).fetchall()
        for pair, _ in pairs:
            first, second = divmod(pair, 2147483647)
            neighbors[first].add(second)
            neighbors[second].add(first)
        unseen, components = ids.copy(), []
        while unseen:
            pending, component = [unseen.pop()], set()
            while pending:
                vertex = pending.pop()
                if vertex in component:
                    continue
                component.add(vertex)
                pending.extend(neighbors[vertex] - component)
            unseen -= component
            components.append(len(component))
        return {
            "prepared_images": len(ids),
            "descriptor_pairs": connection.execute("SELECT COUNT(*) FROM matches").fetchone()[0],
            "verified_nonempty_pairs": len(pairs),
            "inlier_observations": sum(row[1] for row in pairs),
            "connected_component_sizes": sorted(components, reverse=True),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-db", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--images", type=int, default=12)
    args = parser.parse_args()
    reference, root = args.reference_db.resolve(strict=True), args.output.resolve()
    if args.images < 2 or reference.is_relative_to(root):
        raise ValueError("use a new isolated output directory and at least two images")
    root.mkdir(parents=True, exist_ok=False)
    before = sha256(reference)
    env = os.environ.copy()
    for name in (
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
    ):
        env.pop(name, None)
    env.update(
        {
            BACKEND_VARIABLE: "native-success42",
            SFM_PROFILE_VARIABLE: SFM_PROFILE,
            MATCHING_PROFILE_VARIABLE: MATCHING_PROFILE,
            "CUDA_VISIBLE_DEVICES": "",
            "OMP_NUM_THREADS": "8",
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
        }
    )
    env.pop("LD_PRELOAD", None)
    config = verify_colmap(colmap_configuration(env))
    env["LD_LIBRARY_PATH"] = config["library_path"]
    results = []
    for mode in ("exhaustive", "sequential", "vocab_tree"):
        case = root / mode
        case.mkdir()
        database = case / "database.db"
        prepare(reference, database, args.images)
        environment = {**env, "OOOSPLAT_MATCHING_MODE": mode}
        source_command = "sequential_matcher" if mode == "sequential" else "exhaustive_matcher"
        command, audit = matching_arguments(
            [
                source_command,
                "--database_path",
                str(database),
                "--FeatureMatching.use_gpu",
                "0",
                "--SiftMatching.cpu_brute_force_matcher",
                "1",
            ],
            environment,
        )
        command = colmap_sfm_arguments(command, environment)
        # Bound this CPU smoke separately; production retains 32 matching threads.
        command[command.index("--FeatureMatching.num_threads") + 1] = "8"
        audit.update(
            effective_arguments=command,
            execution_scope="CPU brute-force compatibility smoke; no GPU, not production settings",
        )
        record_matching_policy(audit)
        started = time.monotonic()
        with (case / "native.log").open("x") as log:
            process = subprocess.run(
                [config["binary"], *command],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=180,
                check=False,
            )
        result = {
            "mode": mode,
            "exit_code": process.returncode,
            "elapsed_seconds": time.monotonic() - started,
            "policy": audit,
            "graph": graph(database),
        }
        results.append(result)
        report = {
            "scope": "native CPU compatibility, not GPU speed or full reconstruction quality",
            "reference_db": str(reference),
            "reference_sha256": before,
            "reference_unchanged": sha256(reference) == before,
            "colmap": config,
            "cases": results,
        }
        (root / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(
            json.dumps(
                {key: result[key] for key in ("mode", "exit_code", "elapsed_seconds", "graph")}
            ),
            flush=True,
        )
        if process.returncode or not result["graph"]["verified_nonempty_pairs"]:
            raise RuntimeError(f"native smoke failed: {mode}; see {case / 'native.log'}")
    if sha256(reference) != before:
        raise RuntimeError("reference database changed during smoke")


if __name__ == "__main__":
    main()
