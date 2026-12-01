"""Real CUDA/native-verification smoke on a private copy, never a training job."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from ooosplat_060_runtime import configuration as native_configuration
from ooosplat_lightglue import configuration, digest, rescue


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gpu", type=int, choices=range(6), required=True)
    parser.add_argument("--max-pairs", type=int, default=12)
    parser.add_argument("--data-root", type=Path, default=Path("/data1/axzt/3dgs_app"))
    args = parser.parse_args()
    reference, output = (
        args.reference_database.resolve(strict=True),
        args.output.resolve(),
    )
    if (
        output.exists()
        or reference.is_relative_to(output)
        or output.is_relative_to(reference.parent)
    ):
        raise ValueError("smoke output must be NEW and isolated from the reference job")
    environment = os.environ.copy()
    environment.update(
        GPU=str(args.gpu),
        CUDA_VISIBLE_DEVICES=str(args.gpu),
        OOOSPLAT_COLMAP_BACKEND="ooosplat-060",
        OOOSPLAT_LIGHTGLUE_MAX_PAIRS=str(args.max_pairs),
    )
    policy = configuration(environment)
    if policy is None:
        raise ValueError("smoke needs explicit LightGlue experiment configuration")
    runtime = native_configuration(environment)
    card = args.data_root / "stage5/gpu-locks" / f"gpu-{args.gpu}.lock"
    scene = args.data_root / "locks/scene-accuracy.lock"
    with scene.open("a") as compatibility, card.open("a") as lease:
        fcntl.flock(compatibility, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = digest(reference)
        output.mkdir(parents=True, exist_ok=False)
        database = output / "main.db"
        with (
            closing(
                sqlite3.connect(reference.as_uri() + "?mode=ro", uri=True)
            ) as original,
            closing(sqlite3.connect(database)) as copied,
        ):
            original.backup(copied)
            names = sorted(
                name for (name,) in copied.execute("SELECT name FROM images")
            )
        receipt = rescue(database, Path(runtime["binary"]), names, policy, environment)
        if digest(reference) != before:
            raise RuntimeError("reference job database unexpectedly changed")
        report = {
            "status": "passed",
            "scope": "matching/COLMAP geometric verification only; NOT full reconstruction quality",
            "reference_database_sha256": before,
            "reference_unchanged": True,
            "receipt": receipt,
        }
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        print(
            json.dumps(
                {
                    "status": report["status"],
                    "pairs": receipt["candidate_pairs"],
                    "improved_pairs": len(receipt["merge"]["improved_pairs"]),
                    "elapsed_seconds": receipt["elapsed_seconds"],
                }
            )
        )


if __name__ == "__main__":
    main()
