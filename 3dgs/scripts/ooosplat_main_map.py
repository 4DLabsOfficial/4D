"""Build a bounded main map with the upstream OOOSplat COLMAP commands.

Reuse only this job's identical SIFT features/calibration, not its large-input
candidate graph. Original input/database stay untouched. IDs remain stable so
the model and newly verified main-map pairs can extend the full job snapshot.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from ooosplat_cpu_budget import native_command
from ooosplat_matching import MAIN_MAP_IMAGES

PROFILE = "ooosplat-upstream-gpu-v1"
MAX_IMAGES = MAIN_MAP_IMAGES
PAIR_BASE = 2147483647


def subset_database(source: Path, destination: Path, names: list[str]) -> dict:
    if not 2 <= len(names) <= MAX_IMAGES or len(names) != len(set(names)):
        raise ValueError(f"upstream main map needs 2-{MAX_IMAGES} distinct prepared images")
    source = source.resolve(strict=True)
    if destination.exists() or destination.resolve() == source:
        raise ValueError("main-map database must be new")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        inventory = dict(original.execute("SELECT name, image_id FROM images"))
        if not set(names) <= inventory.keys():
            raise ValueError("main-map names missing from this job's database")
        with closing(sqlite3.connect(destination)) as db:
            original.backup(db)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("CREATE TEMP TABLE selected_images (image_id INTEGER PRIMARY KEY)")
            db.executemany(
                "INSERT INTO selected_images VALUES (?)", [(inventory[n],) for n in names]
            )
            # Clear even previously verified pairs: do not silently inherit the
            # large-input seed/thread/retrieval recipe in the upstream main map.
            db.execute("DELETE FROM matches")
            db.execute("DELETE FROM two_view_geometries")
            for table in ("keypoints", "descriptors"):
                db.execute(f"DELETE FROM {table} WHERE image_id NOT IN selected_images")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "pose_priors" in tables:
                db.execute(
                    "DELETE FROM pose_priors WHERE corr_sensor_type=0 "
                    "AND corr_data_id NOT IN selected_images"
                )
            if "frame_data" in tables:
                db.execute(
                    "DELETE FROM frame_data WHERE sensor_type=0 AND data_id NOT IN selected_images"
                )
                db.execute(
                    "DELETE FROM frames WHERE frame_id NOT IN (SELECT frame_id FROM frame_data)"
                )
            db.execute("DELETE FROM images WHERE image_id NOT IN selected_images")
            for table in ("keypoints", "descriptors"):
                if db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != len(names):
                    raise ValueError(f"main-map database lacks complete {table}")
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("main-map database has broken references")
            db.commit()
    return {
        "images": len(names),
        "feature_reuse": "same-job byte-identical SIFT",
        "fresh_matching": True,
        "stable_image_ids": True,
    }


def commands(
    binary: Path,
    database: Path,
    images: Path,
    output: Path,
    input_kind: str,
    tri_ignore_two_view_tracks: int,
) -> list[list[str]]:
    if input_kind not in {"images", "video"} or tri_ignore_two_view_tracks not in {0, 1}:
        raise ValueError("invalid upstream main-map input or quality")
    matcher = "sequential_matcher" if input_kind == "video" else "exhaustive_matcher"
    matching = [
        str(binary),
        matcher,
        "--database_path",
        str(database),
        "--FeatureMatching.use_gpu",
        "1",
        "--FeatureMatching.gpu_index",
        "0",
    ]
    if input_kind == "video":
        matching += ["--SequentialMatching.overlap", "10"]
    mapper = [
        str(binary),
        "mapper",
        "--database_path",
        str(database),
        "--image_path",
        str(images),
        "--output_path",
        str(output),
    ]
    if tri_ignore_two_view_tracks == 0:
        mapper += ["--Mapper.tri_ignore_two_view_tracks", "0"]
    # The only requested deviation from upstream's mapper command is GPU BA.
    mapper += ["--Mapper.ba_use_gpu", "1", "--Mapper.ba_gpu_index", "0"]
    # Private plain-method benchmark only. Production/default argv is unchanged.
    if os.environ.get("SPLAT_PLAIN_SPEED_PROFILE") == "main-gpu-single-verification-v1":
        matching += ["--FeatureMatching.num_threads", "32"]
        mapper += ["--Mapper.num_threads", "16"]
    return [native_command(command, os.environ) for command in (matching, mapper)]


def merge_main_pairs(main_database: Path, full_snapshot: Path) -> dict:
    """Merge only main-map pairs into the private full-image snapshot."""
    if main_database.resolve() == full_snapshot.resolve():
        raise ValueError("main and full databases must differ")
    counts = {}
    with closing(sqlite3.connect(main_database.as_uri() + "?mode=ro", uri=True)) as main:
        selected = {r[0] for r in main.execute("SELECT image_id FROM images")}
        with closing(sqlite3.connect(full_snapshot)) as full:
            if not selected <= {r[0] for r in full.execute("SELECT image_id FROM images")}:
                raise ValueError("main-map IDs do not belong to full snapshot")
            full.execute("CREATE TEMP TABLE selected_images (image_id INTEGER PRIMARY KEY)")
            full.executemany("INSERT INTO selected_images VALUES (?)", [(i,) for i in selected])
            for table in ("matches", "two_view_geometries"):
                # Remove stale subset pairs, including pairs rejected anew.
                full.execute(
                    f"DELETE FROM {table} WHERE pair_id / {PAIR_BASE} IN selected_images "
                    f"AND pair_id % {PAIR_BASE} IN selected_images"
                )
                columns = len(main.execute(f"PRAGMA table_info({table})").fetchall())
                rows = main.execute(f"SELECT * FROM {table}").fetchall()
                if any(
                    r[0] // PAIR_BASE not in selected or r[0] % PAIR_BASE not in selected
                    for r in rows
                ):
                    raise ValueError("main-map pair references another image")
                values = ",".join("?" for _ in range(columns))
                full.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({values})", rows)
                counts[table] = len(rows)
            full.commit()
    return counts


def build(
    pycolmap,
    binary: Path,
    full_snapshot: Path,
    images: Path,
    output: Path,
    names: list[str],
    input_kind: str,
    tri_ignore_two_view_tracks: int,
    timings: dict,
    *,
    matching_rescue=None,
) -> tuple[dict, dict]:
    database = full_snapshot.with_name("upstream-main-map.db")
    audit = {
        "profile": PROFILE,
        "prepared_images": len(names),
        "input_kind": input_kind,
        "selected_files": names,
        **subset_database(full_snapshot, database, names),
    }
    recipe = commands(binary, database, images, output, input_kind, tri_ignore_two_view_tracks)
    audit["effective_commands"] = recipe
    path = full_snapshot.with_name("upstream-main-map.json")
    path.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    for label, command in zip(
        ("main_matching_seconds", "main_mapping_seconds"), recipe, strict=True
    ):
        started = time.perf_counter()
        print("Upstream main-map command: " + json.dumps(command), flush=True)
        from ooosplat_060_ba import run as run_with_upstream_ba
        from runtime_phases import measure
        measured = "main_feature_matching" if label == "main_matching_seconds" else "main_mapping_ba"
        from ooosplat_lease import slot
        with slot(measured), measure(measured):
            run_with_upstream_ba(command, database)
        timings[label] = time.perf_counter() - started
        if label == "main_matching_seconds" and matching_rescue is not None:
            rescue_started = time.perf_counter()
            with slot("neural_feature_matching"), measure("main_match_rescue"):
                audit["lightglue_rescue"] = matching_rescue(database)
            timings["main_lightglue_rescue_seconds"] = time.perf_counter() - rescue_started
            path.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    models = {
        int(p.name): pycolmap.Reconstruction(p)
        for p in output.iterdir()
        if p.is_dir() and p.name.isdecimal() and (p / "cameras.bin").is_file()
    }
    if not models:
        raise RuntimeError("upstream main-map mapper produced no model")
    audit["merged_pairs"] = merge_main_pairs(database, full_snapshot)
    audit["status"] = "complete"
    path.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    return models, audit
