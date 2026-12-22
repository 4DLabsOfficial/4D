"""Opt-in experiment: exhaustive bounded main map BEFORE full video matching.

Native OOOSplat still owns preparation, state, cancellation, undistortion and
Brush. We complete both matching phases before returning from its matcher, then
reuse the already built map in the existing official all-view registration.
No cross-job features/models, fabricated completion or isolated remainder DB.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from ooosplat_main_map import MAX_IMAGES, build, merge_main_pairs
from ooosplat_matching import option_value, prepared_image_count

VARIABLE = "OOOSPLAT_MAIN_MAP_MATCHING_PROFILE"
PROFILE = "exhaustive-then-sequential-v1"
DIRECTORY = "splatcapture-main-first"
RECEIPT = "receipt.json"


def save(path: Path, value: dict) -> None:
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)


def feature_identity(database: Path) -> str:
    """Identity excludes matches, which the second phase is supposed to add."""
    digest = hashlib.sha256()
    with closing(
        sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    ) as db:
        for table, order in (
            ("images", "image_id"),
            ("cameras", "camera_id"),
            ("keypoints", "image_id"),
            ("descriptors", "image_id"),
        ):
            digest.update(table.encode())
            for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}"):
                for value in row:
                    encoded = (
                        value
                        if isinstance(value, bytes)
                        else json.dumps(value).encode()
                    )
                    digest.update(len(encoded).to_bytes(8, "little"))
                    digest.update(encoded)
    return digest.hexdigest()


def plan(
    args: list[str], environment: dict[str, str], matching: dict | None
) -> dict | None:
    profile = environment.get(VARIABLE)
    if not profile:
        return None
    if profile != PROFILE:
        raise ValueError("unknown main-map matching experiment")
    if (
        not args
        or args[0] != "sequential_matcher"
        or any(a in {"-h", "--help", "--version"} for a in args)
    ):
        return None
    if matching is None or matching.get("upstream_command") != "sequential_matcher":
        return None
    if environment.get("OOOSPLAT_COLMAP_BACKEND") != "ooosplat-060":
        raise ValueError(
            "main-first experiment requires the pinned production 0.6 backend"
        )
    if int(environment.get("OOOSPLAT_MAIN_MAP_IMAGES", str(MAX_IMAGES))) != MAX_IMAGES:
        raise ValueError(f"main-first requires a {MAX_IMAGES}-image main-map budget")
    database = Path(option_value(args, "--database_path")).resolve(strict=True)
    count = prepared_image_count(database)
    if count <= MAX_IMAGES:
        return None  # Small jobs retain their existing upstream path.
    workspace = database.parent / DIRECTORY
    if workspace.exists():
        receipt = json.loads((workspace / RECEIPT).read_text())
        if receipt.get("status") != "complete":
            raise ValueError(
                "incomplete main-first experiment; retry must create a fresh job"
            )
        return None  # Bridge/continuation must not rebuild or reuse stale features.
    processing = json.loads(
        (database.parent / "splatcapture-processing.json").read_text()
    )
    features = [
        row for row in processing["commands"] if row["command"] == "feature_extractor"
    ]
    if not features:
        raise ValueError(
            "prepared frame path requires this job's actual extraction receipt"
        )
    images = Path(
        option_value(features[-1]["effective_arguments"], "--image_path")
    ).resolve(strict=True)
    if not images.is_dir():
        raise ValueError("prepared images unavailable")
    from ooosplat_lightglue import configuration as lightglue_configuration

    lightglue = lightglue_configuration(environment)
    extraction = features[-1]["effective_arguments"]

    def extraction_option(name, default):
        return (
            option_value(extraction, name)
            if any(argument.partition("=")[0] == name for argument in extraction)
            else default
        )

    # RootSIFT is the pinned extractor default. Do not reinterpret an explicit
    # different normalization or another feature family as that default.
    if lightglue and (
        extraction_option("--SiftExtraction.normalization", "L1_ROOT").upper() != "L1_ROOT"
        or extraction_option("--FeatureExtraction.type", "SIFT").upper() != "SIFT"
    ):
        raise ValueError("LightGlue experiment requires native SIFT L1_ROOT features")
    return {
        "profile": PROFILE,
        "database_path": str(database),
        "image_path": str(images),
        "prepared_images": count,
        "main_map_max_images": MAX_IMAGES,
        "sequential_arguments": args.copy(),
        "matching_policy": matching,
        "physical_gpu": int(environment["GPU"]),
        "source_input_kind": environment.get("OOOSPLAT_PLAIN_INPUT_KIND", "video"),
        "lightglue_rescue": lightglue,
        "tri_ignore_two_view_tracks": int(
            environment.get("OOOSPLAT_QUALITY", "balanced") != "high"
        ),
    }


def reader_environment(environment: dict[str, str]) -> dict[str, str]:
    selected = environment.copy()
    selected["LD_PRELOAD"] = "/data/3dgs/conda_envs/colmap4/lib/libcrypto.so.3"
    selected["LD_LIBRARY_PATH"] = (
        "/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/lib:"
        "/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/thirdparty:"
        "/data/3dgs/conda_envs/colmap4/lib:/data/3dgs/conda_envs/gsplat-ppisp/lib:"
        "/data/3dgs/conda_envs/gsplat-ppisp/targets/x86_64-linux/lib"
    )
    return selected


def run(
    policy: dict, binary: str, environment: dict[str, str], *, pycolmap=None
) -> dict:
    from ooosplat_060_ba import run as native_run
    from ooosplat_large import ANALYSIS_PYTHON

    gpu = policy["physical_gpu"]
    if gpu not in range(8) or environment.get("CUDA_VISIBLE_DEVICES") != str(gpu):
        raise ValueError("main-first experiment requires its single GPU0-7 lease")
    if pycolmap is None:
        import pycolmap
    database, images = Path(policy["database_path"]), Path(policy["image_path"])
    workspace = database.parent / DIRECTORY
    workspace.mkdir(exist_ok=False)
    receipt = {
        **policy,
        "status": "running",
        "phase": "selection",
        "timings": {},
        "feature_identity": feature_identity(database),
    }
    target = workspace / RECEIPT
    save(target, receipt)
    started = time.monotonic()
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            names = sorted(row[0] for row in db.execute("SELECT name FROM images"))
        order = workspace / "order.json"
        timeline = {}
        dynamic_plan_path = environment.get("OOOSPLAT_DYNAMIC_FRAME_PLAN")
        if dynamic_plan_path:
            dynamic_plan = json.loads(Path(dynamic_plan_path).read_text())
            if dynamic_plan.get("profile") not in {
                "motion-budget-2000-v1", "sharp-frames-best-n-2000-v1",
            }:
                raise ValueError("main map received an unknown dynamic frame plan")
            fps = float(dynamic_plan["source_video"]["fps"])
            expected = set(dynamic_plan["selected_source_indices"])
            actual = set()
            for name in names:
                stem = Path(name).stem
                if not stem.startswith("frame_") or not stem[6:].isdigit():
                    raise ValueError("dynamic video frames lost their source-frame names")
                source_index = int(stem[6:])
                actual.add(source_index)
                timeline[name] = source_index / fps
            if actual != expected or len(actual) != len(names):
                raise ValueError("main map frames differ from the dynamic frame plan")
        save(
            order,
            {
                "input_kind": "images",
                "source_input_kind": policy["source_input_kind"],
                "capture_order_known": True,
                "database_image_order": names,
                **({"source_timestamps_seconds": timeline} if timeline else {}),
            },
        )
        clean = environment.copy()
        clean.pop("LD_PRELOAD", None)
        clean.pop("LD_LIBRARY_PATH", None)
        selection_started = time.monotonic()
        from runtime_phases import PhaseRecorder
        selection_clock = PhaseRecorder(environment)
        selection_clock.switch("main_frame_selection")
        try:
            subprocess.run(
                [
                    ANALYSIS_PYTHON,
                    str(Path(__file__).with_name("select_sfm_keyframes.py")),
                    "--input-dir",
                    str(images),
                    "--output-dir",
                    str(workspace / "keyframes"),
                    "--manifest",
                    str(workspace / "keyframes.json"),
                    "--metrics-csv",
                    str(workspace / "keyframes.csv"),
                    "--order-manifest",
                    str(order),
                    "--max-frames",
                    str(policy["main_map_max_images"]),
                    "--min-frames",
                    "20",
                ],
                env=clean,
                check=True,
            )
        finally:
            selection_clock.close()
        receipt["timings"]["main_selection_seconds"] = (
            time.monotonic() - selection_started
        )
        selected = json.loads((workspace / "keyframes.json").read_text())[
            "selected_files"
        ]
        receipt.update(selected_files=selected, phase="exhaustive_main_map")
        save(target, receipt)
        models = workspace / "main_sparse"
        models.mkdir()
        print(
            "[SplatCapture main-first] exhaustive main-map matching/mapping", flush=True
        )
        extras = {}
        if policy.get("lightglue_rescue"):
            from ooosplat_lightglue import rescue

            extras["matching_rescue"] = lambda subset: rescue(
                subset, Path(binary), selected, policy["lightglue_rescue"], environment
            )
        _, audit = build(
            pycolmap,
            Path(binary),
            database,
            images,
            models,
            selected,
            "images",
            policy["tri_ignore_two_view_tracks"],
            receipt["timings"],
            **extras,
        )
        receipt.update(
            main_map_audit=audit, main_models_path=str(models), phase="full_sequential"
        )
        save(target, receipt)
        print(
            "[SplatCapture main-first] full chronological sequential matching/loop detection",
            flush=True,
        )
        sequential_started = time.monotonic()
        candidate_profile = environment.get("OOOSPLAT_CANDIDATE_PROFILE")
        if candidate_profile:
            from ooosplat_sp_candidates import PROFILE as SP_PROFILE
            if (candidate_profile != SP_PROFILE or environment.get("OOOSPLAT_PLAIN_SFM_PROFILE")
                    != "plain-seeded-superpoint-lightglue-v1"):
                raise ValueError("Skipping full SIFT requires the explicit SP retrieval experiment")
            receipt["full_sequential_matching_skipped"] = True
            receipt["replacement_candidate_profile"] = candidate_profile
            print("[SplatCapture SP candidates] full-video SIFT matching skipped; "
                  "temporal/main-map/retrieval proposals will be matched by SP+LightGlue", flush=True)
        else:
            native_run([binary, *policy["sequential_arguments"]], database)
        receipt["timings"]["full_sequential_matching_seconds"] = (
            time.monotonic() - sequential_started
        )
        # Preserve the freshly built main geometry even when a later matcher
        # rejects/rechecks a main-main candidate. Keep ALL cross/remaining pairs.
        receipt["merged_pairs"] = merge_main_pairs(
            database.with_name("upstream-main-map.db"), database
        )
        if feature_identity(database) != receipt["feature_identity"]:
            raise ValueError("features/calibration changed during matching")
        receipt.update(status="complete", phase="complete")
        receipt["timings"]["main_first_total_seconds"] = time.monotonic() - started
        save(target, receipt)
        return receipt
    except Exception as error:
        receipt.update(status="failed", error_type=type(error).__name__)
        save(target, receipt)
        raise


def validate_receipt(
    path: Path, database: Path, images: Path, names: list[str]
) -> dict:
    database = database.resolve(strict=True)
    expected = database.parent / DIRECTORY / RECEIPT
    if path.is_symlink() or path.resolve(strict=True) != expected:
        raise ValueError(
            "prebuilt main map must belong to this job's database workspace"
        )
    receipt = json.loads(path.read_text())
    if (
        receipt.get("status") != "complete"
        or receipt.get("profile") != PROFILE
        or Path(receipt["database_path"]).resolve() != database
        or Path(receipt["image_path"]).resolve() != images.resolve()
        or receipt.get("selected_files") != names
        or receipt.get("prepared_images") != prepared_image_count(database)
        or receipt.get("feature_identity") != feature_identity(database)
    ):
        raise ValueError(
            "prebuilt main map receipt is incomplete or belongs to another input"
        )
    models = Path(receipt["main_models_path"])
    if (
        models.is_symlink()
        or models.resolve(strict=True) != expected.parent / "main_sparse"
    ):
        raise ValueError("prebuilt models escaped their workspace")
    return receipt


def reuse(
    pycolmap,
    receipt_path: Path,
    database: Path,
    images: Path,
    names: list[str],
    output: Path,
    timings: dict,
) -> tuple[dict, dict]:
    started = time.monotonic()
    receipt = validate_receipt(receipt_path, database, images, names)
    if output.is_symlink() or not output.is_dir() or any(output.iterdir()):
        raise ValueError("prebuilt map destination must be a new empty model directory")
    models = {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        inventory = dict(db.execute("SELECT image_id, name FROM images"))
    for source in Path(receipt["main_models_path"]).iterdir():
        if source.is_dir() and source.name.isdecimal():
            reconstruction = pycolmap.Reconstruction(source)
            if not reconstruction.num_reg_images() or any(
                inventory.get(int(i)) != image.name or image.name not in names
                for i, image in reconstruction.images.items()
            ):
                raise ValueError(
                    "prebuilt model image IDs do not belong to the selected input"
                )
            shutil.copytree(source, output / source.name)
            models[int(source.name)] = pycolmap.Reconstruction(output / source.name)
    if not models:
        raise ValueError("prebuilt main map contains no reconstruction")
    # The heavy work happened in the native matching stage, not the mapper.
    timings["main_map_reuse_seconds"] = time.monotonic() - started
    return models, {
        **receipt["main_map_audit"],
        "reused_prebuilt_main_map": True,
        "prebuilt_receipt": str(receipt_path),
        "prior_phase_timings": receipt["timings"],
    }


if __name__ == "__main__":
    run(json.loads(sys.argv[1]), sys.argv[2], os.environ.copy())
