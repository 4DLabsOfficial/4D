"""Exercise two-level native SfM on an isolated, read-only small reference.

This overrides the main-map budget ONLY in the smoke's child environment to
exercise remaining-image registration. It does not measure 500/1920 quality,
does not admit an App job, and never changes production configuration.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from ooosplat_engine import (
    BA_PROFILE,
    BA_PROFILE_VARIABLE,
    BACKEND_VARIABLE,
    SFM_PROFILE,
    SFM_PROFILE_VARIABLE,
    colmap_configuration,
    engine_environment,
    verify_colmap,
)
from ooosplat_large import PROFILE, PROFILE_VARIABLE, plan, record
from ooosplat_main_map import PROFILE as UPSTREAM_MAIN_PROFILE


def source_receipt(database: Path, images: Path) -> dict:
    digest = hashlib.sha256()
    with database.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        names = sorted(row[0] for row in db.execute("SELECT name FROM images"))
        counts = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "images",
                "keypoints",
                "descriptors",
                "matches",
                "two_view_geometries",
            )
        }
    files = {name: (images / name).stat().st_size for name in names}
    return {
        "database_sha256": digest.hexdigest(),
        "counts": counts,
        "image_sizes": files,
    }


def smoke_validation(mapping: dict, stages: dict, source_count: int) -> dict:
    """Acceptance for this smoke only, never a production quality gate."""
    final = mapping.get("registered_images", 0)
    main = stages.get("main_map", {}).get("registered_images", 0)
    return {
        "all_source_images_retained": stages.get("input_images") == source_count,
        "native_complete": mapping.get("stage") == "complete",
        "remaining_registration_exercised": final > main > 0,
        "enough_views_for_gpu_solver": final >= 51,
        "nonempty_geometry": mapping.get("points3D", 0) > 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gpu", type=int, choices=range(6), required=True)
    parser.add_argument("--main-images", type=int, default=60)
    parser.add_argument("--input-kind", choices=("video", "images"), default="images")
    parser.add_argument("--allow-two-view-tracks", action="store_true")
    parser.add_argument("--upstream-main-map", action="store_true")
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--data-root", type=Path, default=Path("/data1/3dgs/3dgs_app"))
    args = parser.parse_args()
    database, images = (
        args.database.resolve(strict=True),
        args.images.resolve(strict=True),
    )
    root = args.output.resolve()
    if (
        root.is_relative_to(database.parent)
        or database.is_relative_to(root)
        or root.is_relative_to(images)
        or images.is_relative_to(root)
    ):
        raise ValueError("smoke output must be isolated from reference data")
    before = source_receipt(database, images)
    count = before["counts"]["images"]
    if not 51 <= count <= 200 or not 20 <= args.main_images < count:
        raise ValueError("use 51–200 real images and a smaller 20+ main-map smoke budget")
    env = engine_environment(args.gpu)
    env.update(
        {
            "GPU": str(args.gpu),
            BACKEND_VARIABLE: "native-success42",
            SFM_PROFILE_VARIABLE: SFM_PROFILE,
            BA_PROFILE_VARIABLE: BA_PROFILE,
            PROFILE_VARIABLE: PROFILE,
            "OOOSPLAT_MAPPING_MODE": "two-level",
            "OOOSPLAT_MAIN_MAP_IMAGES": str(args.main_images),
        }
    )
    native = verify_colmap(colmap_configuration(env))
    env["LD_LIBRARY_PATH"] = native["library_path"]
    env.pop("LD_PRELOAD", None)
    card = args.data_root / "stage5/gpu-locks" / f"gpu-{args.gpu}.lock"
    scene = args.data_root / "locks/scene-accuracy.lock"
    with scene.open("a") as compat, card.open("a") as lease:
        fcntl.flock(compat, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        free = subprocess.check_output(
            [
                "nvidia-smi",
                f"--id={args.gpu}",
                "--query-gpu=memory.free",
                "--format=csv,noheader,nounits",
            ],
            text=True,
        )
        if int(free.strip()) < 32768:
            raise RuntimeError("leased card has insufficient free memory")
        root.mkdir(parents=True, exist_ok=False)
        colmap = root / "work/colmap"
        colmap.mkdir(parents=True)
        frames = root / "work/frames"
        frames.symlink_to(images, target_is_directory=True)
        copied = colmap / "database.db"
        with (
            closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(copied)) as target,
        ):
            source.backup(target)
        # Provenance is explicit: this is an isolated smoke snapshot, NOT a new
        # feature/matching run and NOT an App job or a production result.
        (colmap / "splatcapture-matching.json").write_text(
            json.dumps(
                {
                    "database_path": str(copied),
                    "prepared_images": count,
                    "selected_command": (
                        "sequential_matcher" if args.input_kind == "video" else "exhaustive_matcher"
                    ),
                    "upstream_command": (
                        "sequential_matcher" if args.input_kind == "video" else "exhaustive_matcher"
                    ),
                    "purpose": "isolated-small-reference-smoke",
                    "source_database": str(database),
                }
            )
        )
        policy = plan(
            [
                "mapper",
                "--database_path",
                str(copied),
                "--image_path",
                str(frames),
                "--output_path",
                str(colmap / "sparse"),
                "--Mapper.tri_ignore_two_view_tracks",
                "0" if args.allow_two_view_tracks else "1",
            ],
            env,
        )
        if args.upstream_main_map:
            policy["main_map_profile"] = UPSTREAM_MAIN_PROFILE
        record(policy)
        command = [
            sys.executable,
            str(Path(__file__).with_name("ooosplat_large.py")),
            json.dumps(policy),
            native["binary"],
        ]
        started = time.monotonic()
        print(
            f"Two-level smoke started: {count} real images / "
            f"main budget {args.main_images}, GPU{args.gpu}",
            flush=True,
        )
        with (root / "smoke.log").open("x") as log:
            child = subprocess.Popen(
                command,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                pass_fds=(compat.fileno(), lease.fileno()),
                start_new_session=True,
            )
            try:
                code = child.wait(timeout=args.timeout)
            except BaseException:
                os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
                raise
        unchanged = source_receipt(database, images) == before
        result = json.loads((colmap / "splatcapture-mapping.json").read_text())
        stages = json.loads(Path(result["report"]).read_text()) if "report" in result else {}
        validation = smoke_validation(result, stages, count)
        receipt = {
            "purpose": "native-small-model-smoke; NOT full 500/1920 quality or timing",
            "source_database": str(database),
            "source_images": str(images),
            "source_unchanged": unchanged,
            "source_receipt": before,
            "physical_gpu": args.gpu,
            "cuda_visible_devices": env["CUDA_VISIBLE_DEVICES"],
            "returncode": code,
            "elapsed_seconds": time.monotonic() - started,
            "mapping": result,
            "validation": validation,
        }
        (root / "report.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(
            json.dumps({key: value for key, value in receipt.items() if key != "source_receipt"}),
            flush=True,
        )
        if code or not unchanged or not all(validation.values()):
            raise RuntimeError("native two-level smoke failed; inspect isolated smoke.log")


if __name__ == "__main__":
    main()
