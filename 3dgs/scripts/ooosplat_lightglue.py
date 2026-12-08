"""Opt-in same-SIFT LightGlue rescue, isolated and COLMAP-verified.

Only changes matches in this job's main-map database. Existing valid geometry
is retained unless the fresh native verification finds strictly more inliers.
No new keypoints, intrinsics, cross-job cache, camera gate or runtime download.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

VARIABLE = "OOOSPLAT_LIGHTGLUE_PROFILE"
PROFILE = "same-sift-verified-rescue-v1"
PAIR_BASE = 2147483647
SOURCE_COMMIT = "eb42fee2d71449efb0aa5c10549752b5d75384d8"
SOURCE_SHA256 = "dcb75b9cad1985c5e7a537c512d4318d47fbcc99df75b39a513de60e027c039f"
WEIGHTS_SHA256 = "5b52b8d9982d43532dc042606b346bb9594c9f5a4bd6f64362c63866287b4ac0"
ARCHIVE_SHA256 = "e5c696a4c69be4e335b090ce3f70da1060f8aa52e61d463e96a930ebefd57a19"


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def configuration(environment: dict[str, str]) -> dict | None:
    if not environment.get(VARIABLE):
        return None
    if environment[VARIABLE] != PROFILE:
        raise ValueError("unknown LightGlue experiment")
    if (
        environment.get("OOOSPLAT_MAIN_MAP_MATCHING_PROFILE")
        != "exhaustive-then-sequential-v1"
    ):
        raise ValueError(
            "LightGlue rescue requires the isolated exhaustive-main-first experiment"
        )
    runtime = Path(environment["OOOSPLAT_LIGHTGLUE_RUNTIME"]).resolve(strict=True)
    manifest = json.loads((runtime / "runtime.json").read_text())
    if manifest["source_commit"] != SOURCE_COMMIT:
        raise ValueError("LightGlue source revision mismatch")
    for key in ("source", "weights"):
        path = Path(manifest[key]["path"]).resolve(strict=True)
        expected = SOURCE_SHA256 if key == "source" else WEIGHTS_SHA256
        if (
            not path.is_relative_to(runtime)
            or manifest[key]["sha256"] != expected
            or digest(path) != expected
        ):
            raise ValueError(f"LightGlue {key} identity mismatch")
    # Do not resolve a venv's interpreter symlink and bypass its site-packages.
    python = Path(environment["OOOSPLAT_LIGHTGLUE_PYTHON"])
    if not python.is_absolute() or not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError("LightGlue interpreter is not executable")
    budget = int(environment.get("OOOSPLAT_LIGHTGLUE_MAX_PAIRS", "512"))
    window = int(environment.get("OOOSPLAT_LIGHTGLUE_NEIGHBORS", "4"))
    if not 1 <= budget <= 4096 or not 1 <= window <= 10:
        raise ValueError("invalid LightGlue candidate budget")
    return {
        "profile": PROFILE,
        "runtime": str(runtime),
        "python": str(python),
        "source_commit": SOURCE_COMMIT,
        "source": manifest["source"],
        "weights": manifest["weights"],
        "max_pairs": budget,
        "neighbor_window": window,
        "candidate_policy": "weak chronological neighbors, then raw cross-component/weak pairs; native loop matching retained",
        "feature_policy": "identical native RootSIFT; original full keypoint indices; no re-extraction",
    }


def pair_id(first: int, second: int) -> int:
    if first == second or not 0 < min(first, second) < max(first, second) < PAIR_BASE:
        raise ValueError("invalid COLMAP image pair")
    return min(first, second) * PAIR_BASE + max(first, second)


def candidate_pairs(
    database: Path, names: list[str], budget: int, window: int
) -> list[int]:
    if not 1 <= budget <= 4096 or not 1 <= window <= 10 or not 2 <= len(names) <= 500:
        raise ValueError("invalid bounded main-map LightGlue candidate request")
    with closing(
        sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    ) as db:
        inventory = dict(db.execute("SELECT name, image_id FROM images"))
        if len(names) != len(set(names)) or set(names) != set(inventory):
            raise ValueError(
                "LightGlue selection must cover exactly this private main-map inventory"
            )
        ids = [inventory[name] for name in names]
        geometries = {
            p: rows
            for p, rows, config in db.execute(
                "SELECT pair_id, rows, config FROM two_view_geometries"
            )
            if config in {2, 3, 4, 5, 6} and rows > 0
        }
        raw = dict(db.execute("SELECT pair_id, rows FROM matches"))
    parent = {i: i for i in ids}

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for pair in geometries:
        first, second = divmod(pair, PAIR_BASE)
        if first not in parent or second not in parent:
            raise ValueError("main-map matches contain another image")
        parent[find(second)] = find(first)
    # 30 is a candidate *priority*, never a registration/rejection threshold.
    neighbors = [
        pair_id(ids[i], ids[j])
        for offset in range(1, window + 1)
        for i in range(len(ids) - offset)
        for j in [i + offset]
        if geometries.get(pair_id(ids[i], ids[j]), 0) < 30
    ]
    ranks = {value: i for i, value in enumerate(ids)}
    extras = []
    for pair, count in raw.items():
        first, second = divmod(pair, PAIR_BASE)
        if first not in parent or second not in parent:
            raise ValueError("raw main-map pair contains another image")
        if count >= 15 and geometries.get(pair, 0) < 30:
            extras.append(
                (
                    find(first) == find(second),
                    -count,
                    abs(ranks[first] - ranks[second]),
                    pair,
                )
            )
    # Interleave local and nonlocal candidates: don't exhaust the whole budget
    # on temporal neighbors or exclude loop candidates by a fixed frame distance.
    candidates, seen = [], set()
    extras = [row[-1] for row in sorted(extras)]
    for index in range(max(len(neighbors), len(extras))):
        for pool in (neighbors, extras):
            if index < len(pool) and pool[index] not in seen:
                candidates.append(pool[index])
                seen.add(pool[index])
                if len(candidates) == budget:
                    return candidates
    return candidates


def merge_verified(candidate: Path, target: Path, pairs: list[int]) -> dict:
    from ooosplat_main_first import feature_identity

    if candidate.resolve() == target.resolve() or feature_identity(
        candidate
    ) != feature_identity(target):
        raise ValueError(
            "verified rescue must use identical private-job features and calibration"
        )
    changed, unchanged = [], []
    with (
        closing(sqlite3.connect(candidate.as_uri() + "?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(target)) as destination,
    ):
        try:
            destination.execute("BEGIN IMMEDIATE")
            feature_counts = dict(
                destination.execute("SELECT image_id, rows FROM keypoints")
            )
            for pair in pairs:
                new = source.execute(
                    "SELECT * FROM two_view_geometries WHERE pair_id=?", (pair,)
                ).fetchone()
                old = destination.execute(
                    "SELECT rows FROM two_view_geometries WHERE pair_id=?", (pair,)
                ).fetchone()
                # The native verifier already applies its own RANSAC defaults.
                if (
                    not new
                    or new[1] <= (old[0] if old else 0)
                    or new[4] not in {2, 3, 4, 5, 6}
                ):
                    unchanged.append(pair)
                    continue
                import struct

                first, second = divmod(pair, PAIR_BASE)
                for table in ("matches", "two_view_geometries"):
                    row = source.execute(
                        f"SELECT * FROM {table} WHERE pair_id=?", (pair,)
                    ).fetchone()
                    if not row:
                        raise ValueError("missing verified rescue raw matches")
                    if row[2] != 2 or len(row[3]) != row[1] * 8:
                        raise ValueError("invalid native verified match array")
                    for a, b in struct.iter_unpack("<II", row[3]):
                        if a >= feature_counts[first] or b >= feature_counts[second]:
                            raise ValueError(
                                "verified match no longer refers to original keypoints"
                            )
                    columns = len(
                        destination.execute(f"PRAGMA table_info({table})").fetchall()
                    )
                    if len(row) != columns:
                        raise ValueError("rescue database schema differs")
                    destination.execute(
                        f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' for _ in row)})",
                        row,
                    )
                changed.append(
                    {
                        "pair_id": pair,
                        "old_inliers": old[0] if old else 0,
                        "new_inliers": new[1],
                    }
                )
            destination.commit()
        except Exception:
            destination.rollback()
            raise
    return {"improved_pairs": changed, "unchanged_pairs": unchanged}


def rescue(
    database: Path,
    binary: Path,
    names: list[str],
    policy: dict,
    environment: dict[str, str],
) -> dict:
    from ooosplat_060_ba import native_environment
    from ooosplat_main_first import feature_identity, save

    gpu = environment.get("GPU")
    if (
        gpu not in {str(i) for i in range(8)}
        or environment.get("CUDA_VISIBLE_DEVICES") != gpu
    ):
        raise ValueError("LightGlue requires the same single GPU0-7 task lease")
    root = database.parent / "lightglue-rescue"
    root.mkdir(exist_ok=False)
    receipt = {
        **policy,
        "status": "running",
        "physical_gpu": int(gpu),
        "feature_identity": feature_identity(database),
    }
    save(root / "receipt.json", receipt)
    started = time.monotonic()
    try:
        pairs = candidate_pairs(
            database, names, policy["max_pairs"], policy["neighbor_window"]
        )
        candidate = root / "candidate.db"
        with (
            closing(
                sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
            ) as original,
            closing(sqlite3.connect(candidate)) as copied,
        ):
            original.backup(copied)
            for table in ("matches", "two_view_geometries"):
                copied.executemany(
                    f"DELETE FROM {table} WHERE pair_id=?", [(p,) for p in pairs]
                )
            copied.commit()
        plan = root / "plan.json"
        save(
            plan,
            {
                **policy,
                "database": str(database),
                "pairs": pairs,
                "output": str(root / "matches.txt"),
            },
        )
        clean = environment.copy()
        clean.pop("LD_PRELOAD", None)
        clean.pop("LD_LIBRARY_PATH", None)
        for variable in (
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
        ):
            clean.pop(variable, None)
        if pairs:
            infer_started = time.monotonic()
            subprocess.run(
                [
                    policy["python"],
                    str(Path(__file__).with_name("ooosplat_lightglue_infer.py")),
                    str(plan),
                ],
                check=True,
                env=clean,
            )
            receipt["inference_seconds"] = time.monotonic() - infer_started
            receipt["inference"] = json.loads((root / "matches.stats.json").read_text())
            verify = [
                str(binary),
                "matches_importer",
                "--database_path",
                str(candidate),
                "--match_list_path",
                str(root / "matches.txt"),
                "--match_type",
                "raw",
                "--FeatureMatching.use_gpu",
                "1",
                "--FeatureMatching.gpu_index",
                "0",
            ]
            from ooosplat_cpu_budget import native_command
            verify = native_command(verify, environment)
            receipt["verification_command"] = verify
            save(root / "receipt.json", receipt)
            verify_started = time.monotonic()
            subprocess.run(verify, check=True, env=native_environment(environment))
            receipt["verification_seconds"] = time.monotonic() - verify_started
            receipt["merge"] = merge_verified(candidate, database, pairs)
        else:
            receipt["merge"] = {"improved_pairs": [], "unchanged_pairs": []}
        if feature_identity(database) != receipt["feature_identity"]:
            raise ValueError("LightGlue unexpectedly modified features/intrinsics")
        receipt.update(
            status="complete",
            candidate_pairs=len(pairs),
            elapsed_seconds=time.monotonic() - started,
        )
        save(root / "receipt.json", receipt)
        return receipt
    except Exception as exc:
        receipt.update(
            status="failed",
            error_type=type(exc).__name__,
            elapsed_seconds=time.monotonic() - started,
        )
        save(root / "receipt.json", receipt)
        raise  # No silent fallback or false learned-matcher completion.
