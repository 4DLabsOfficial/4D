"""Stage5 two-level SfM adapted to OOOSplat, only for explicitly selected jobs.

All source images and the current job's calibrated matching database are kept.
This is a bounded main map, NOT a cap on registration or Brush training views.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from ooosplat_main_first import DIRECTORY as MAIN_FIRST_DIRECTORY
from ooosplat_main_first import PROFILE as MAIN_FIRST_PROFILE
from ooosplat_main_first import RECEIPT as MAIN_FIRST_RECEIPT
from ooosplat_main_first import VARIABLE as MAIN_FIRST_VARIABLE
from ooosplat_main_first import validate_receipt
from ooosplat_main_map import PROFILE as UPSTREAM_MAIN_PROFILE
from ooosplat_matching import DEFAULT_TREE, MAIN_MAP_IMAGES, option_value, prepared_image_count
from ooosplat_routing import PROFILE as PROCESSING_PROFILE
from ooosplat_routing import PROFILE_VARIABLE as PROCESSING_VARIABLE

PROFILE_VARIABLE = "OOOSPLAT_LARGE_DATASET_PROFILE"
PROFILE = "stage5-two-level-500-v1"
PYCOLMAP = "/data/3dgs/toolchains/colmap4-ceres-cudss/venv/bin/python"
ANALYSIS_PYTHON = "/data/3dgs/conda_envs/gsplat-ppisp/bin/python"
PRELOAD = "/data/3dgs/conda_envs/colmap4/lib/libcrypto.so.3"
POLICY_FILE = "splatcapture-mapping.json"
PHASE_MARKER = "@@SPLATCAPTURE_TWO_LEVEL_PHASE\t"
PHASES = {
    "selection": (66, "Selecting main-map keyframes"),
    "features": (67, "Reusing this job's existing features and matches"),
    "main_map": (68, "Reconstructing the keyframe map"),
    "pair_matching": (77, "Matching additional pairs within the main-map budget"),
    "recovery_main": (79, "Retrying main-map reconstruction"),
    "registration": (82, "Registering the remaining images"),
    "triangulation": (90, "Triangulating all registered views"),
    "bundle_adjustment": (95, "Final global GPU bundle adjustment"),
    "complete": (99, "Two-level SfM complete; resuming OOOSplat"),
}


def configuration(environment: dict[str, str]) -> dict | None:
    profile = environment.get(PROFILE_VARIABLE)
    if profile is None:
        return None
    if profile != PROFILE or environment.get("OOOSPLAT_COLMAP_BACKEND") not in {
        "native-success42", "ooosplat-060"
    }:
        raise ValueError("large datasets require the explicit profile and pinned COLMAP 4.2")
    maximum = int(environment.get("OOOSPLAT_MAIN_MAP_IMAGES", str(MAIN_MAP_IMAGES)))
    if maximum < 20:
        raise ValueError("main-map budget must be at least 20")
    mode = environment.get("OOOSPLAT_MAPPING_MODE", "auto")
    if mode not in {"auto", "incremental", "two-level"}:
        raise ValueError("unknown mapping mode")
    return {
        "profile": profile,
        "mode": mode,
        "main_map_max_images": maximum,
        "auto_threshold": maximum,
        "all_source_images_retained": True,
        "ba_function_tolerance": 0.0,
        "reuse": "same-job completed database snapshot",
        "source": "Stage5 selector and official COLMAP registration/triangulation/BA",
        "ba_policy": environment.get("OOOSPLAT_BA_PROFILE", "legacy"),
    }


def plan(args: list[str], environment: dict[str, str]) -> dict | None:
    if not args or args[0] != "mapper" or any(a in {"-h", "--help", "--version"} for a in args):
        return None
    config = configuration(environment)
    if config is None or config["mode"] == "incremental":
        return None
    # OOOSplat's reshoot/continuation must retain its own fixed baseline model.
    if any(a.partition("=")[0] == "--input_path" for a in args):
        return None
    database = Path(option_value(args, "--database_path")).resolve(strict=True)
    count = prepared_image_count(database)
    if config["mode"] == "auto" and count <= config["main_map_max_images"]:
        return None
    known = {
        "--database_path",
        "--image_path",
        "--output_path",
        "--Mapper.num_threads",
        "--Mapper.ba_use_gpu",
        "--Mapper.ba_gpu_index",
        "--Mapper.tri_ignore_two_view_tracks",
        "--Mapper.ba_local_backend",
        "--Mapper.ba_global_backend",
        "--log_level",
    }
    index = 1
    while index < len(args):
        flag, equal, _ = args[index].partition("=")
        if flag not in known:
            raise ValueError(f"unsupported two-level mapper option: {flag}")
        if not equal and (index + 1 == len(args) or args[index + 1].startswith("--")):
            raise ValueError(f"missing mapper option: {flag}")
        index += 1 if equal else 2
    images = Path(option_value(args, "--image_path")).resolve(strict=True)
    output = Path(option_value(args, "--output_path")).resolve()
    if (
        not images.is_dir()
        or output == database.parent
        or not output.is_relative_to(database.parent)
    ):
        raise ValueError("two-level output must be inside this job's COLMAP workspace")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("refusing to overwrite a nonempty sparse model")
    audit = database.parent / "splatcapture-matching.json"
    if not audit.is_file():
        raise ValueError("two-level SfM requires this job's recorded completed matching policy")
    matching = json.loads(audit.read_text())
    if (
        matching.get("prepared_images") != count
        or Path(matching["database_path"]).resolve() != database
    ):
        raise ValueError("matching policy does not describe this database")
    return {
        **config,
        "prepared_images": count,
        "database_path": str(database),
        "image_path": str(images),
        "output_path": str(output),
        "matching_command": matching["selected_command"],
        "capture_order_known": matching["selected_command"] == "sequential_matcher",
        "input_kind": "video" if matching["upstream_command"] == "sequential_matcher" else "images",
        "tri_ignore_two_view_tracks": option_value(args, "--Mapper.tri_ignore_two_view_tracks")
        if any(a.partition("=")[0] == "--Mapper.tri_ignore_two_view_tracks" for a in args)
        else "1",
        "effective_mapper_arguments": args,
        "main_map_profile": (
            UPSTREAM_MAIN_PROFILE
            if environment.get(PROCESSING_VARIABLE) == PROCESSING_PROFILE else None
        ),
        "stage": "planned",
    }


def record(policy: dict) -> None:
    path = Path(policy["database_path"]).parent / POLICY_FILE
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def progress_message(message: str, job_dir: Path) -> tuple[float, str] | None:
    paths = sorted((job_dir / "ooosplat").glob("*/work/colmap/" + POLICY_FILE))
    if not paths:
        return None
    try:
        policy = json.loads(paths[-1].read_text())
        phase = policy.get("stage")
        if phase not in PHASES:
            return None
        percent, label = PHASES[phase]
        if phase == "bundle_adjustment" and policy.get("ba_policy") == "upstream-060-v1":
            label = "Final global bundle adjustment (automatic backend selection)"
        if phase in {"main_map", "recovery_main"}:
            label += f" (up to {policy['main_map_max_images']} images)"
        # Phases are explicit work boundaries, NOT predicted elapsed-time progress.
        return percent, label
    except (OSError, ValueError, KeyError, TypeError):
        return None


def run(policy: dict, binary: str, environment: dict[str, str]) -> None:
    gpu = int(environment["GPU"])
    if gpu not in range(8) or environment.get("CUDA_VISIBLE_DEVICES") != str(gpu):
        raise ValueError("two-level SfM may only use the job's single GPU0-7 lease")
    started = time.monotonic()
    database, images = Path(policy["database_path"]), Path(policy["image_path"])
    workspace = database.parent / "splatcapture-two-level"
    workspace.mkdir(exist_ok=False)
    (workspace / "input").symlink_to(images, target_is_directory=True)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        names = sorted(row[0] for row in db.execute("SELECT name FROM images"))
    # A prepared frame collection is not a freshly decoded video. Use Stage5's
    # budget-feasible image policy; don't fabricate an FPS or impose a 4-FPS floor.
    order = workspace / "order.json"
    order.write_text(
        json.dumps(
            {
                "input_kind": "images",
                "source_input_kind": policy["input_kind"],
                "capture_order_known": policy["capture_order_known"],
                "database_image_order": names,
            }
        )
    )
    clean = environment.copy()
    clean.pop("LD_PRELOAD", None)
    clean.pop("LD_LIBRARY_PATH", None)
    scripts = Path(__file__).resolve().parent
    keyframes = workspace / "keyframes.json"
    policy["stage"] = "selection"
    record(policy)
    print("[SplatCapture register-phase] " + PHASE_MARKER + "selection", flush=True)
    prebuilt = None
    if environment.get(MAIN_FIRST_VARIABLE) == MAIN_FIRST_PROFILE and policy["input_kind"] == "video":
        prebuilt = database.parent / MAIN_FIRST_DIRECTORY / MAIN_FIRST_RECEIPT
        selected = json.loads((prebuilt.parent / "keyframes.json").read_text())
        validate_receipt(prebuilt, database, images, selected["selected_files"])
        # Selection already happened before the exhaustive map; do not choose
        # a different set after sequential matching or run the selector twice.
        keyframes.write_text(json.dumps(selected, ensure_ascii=False, indent=2) + "\n")
    else:
        subprocess.run(
        [
            ANALYSIS_PYTHON,
            str(scripts / "select_sfm_keyframes.py"),
            "--input-dir",
            str(images),
            "--output-dir",
            str(workspace / "keyframes"),
            "--manifest",
            str(keyframes),
            "--metrics-csv",
            str(workspace / "keyframes.csv"),
            "--order-manifest",
            str(order),
            "--max-frames",
            str(policy["main_map_max_images"]),
            "--min-frames",
            "20",
        ],
            check=True,
            env=clean,
        )
    # Preserve SIMPLE_RADIAL, original alpha/images and high-preset two-view tracks.
    native = environment.copy()
    native["LD_PRELOAD"] = PRELOAD
    if environment.get("OOOSPLAT_COLMAP_BACKEND") == "ooosplat-060":
        # PyCOLMAP is only the existing model/database reader here. Its ABI
        # libraries must NOT be mixed into the new standalone COLMAP runtime.
        native["LD_LIBRARY_PATH"] = ":".join((
            "/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/lib",
            "/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/thirdparty",
            "/data/3dgs/conda_envs/colmap4/lib",
            "/data/3dgs/conda_envs/gsplat-ppisp/lib",
            "/data/3dgs/conda_envs/gsplat-ppisp/targets/x86_64-linux/lib",
        ))
        native["OOOSPLAT_BA_DATABASE"] = str(database)
    command = [
        PYCOLMAP,
        str(scripts / "run_colmap42_two_level.py"),
        "--source-path",
        str(workspace),
        "--keyframe-manifest",
        str(keyframes),
        "--image-order-manifest",
        str(order),
        "--colmap",
        binary,
        "--camera",
        "SIMPLE_RADIAL",
        "--vocab-tree-path",
        str(DEFAULT_TREE),
        "--prepared-database",
        str(database),
        "--raw-output-path",
        policy["output_path"],
        "--main-map-max-images",
        str(policy["main_map_max_images"]),
        "--recovery-max-images",
        str(policy["main_map_max_images"]),
        "--mapper-num-threads",
        "8",
        "--loop-detection-num-threads",
        "32",
        "--geometry-random-seed",
        "42",
        "--ba-function-tolerance",
        "0",
        "--tri-ignore-two-view-tracks",
        policy["tri_ignore_two_view_tracks"],
    ]
    if policy.get("main_map_profile"):
        command += [
            "--main-map-profile", policy["main_map_profile"],
            "--main-map-input-kind", policy["input_kind"],
        ]
    if prebuilt is not None:
        command += ["--prebuilt-main-map-receipt", str(prebuilt)]
        policy["main_map_matching_profile"] = MAIN_FIRST_PROFILE
        policy["prebuilt_main_map_receipt"] = str(prebuilt)
    policy["two_level_command"] = command
    record(policy)
    # Same process group/cgroup as the engine: cancellation kills all owned work.
    with subprocess.Popen(
        command, env=native, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
    ) as child:
        for line in child.stdout:
            if line.startswith("@@GSPLAT_SFM_PHASE\t"):
                phase = json.loads(line.split("\t", 1)[1])["phase"]
                if phase == "main_map" and policy["stage"] == "pair_matching":
                    phase = "recovery_main"
                policy["stage"] = phase
                record(policy)
                print("[SplatCapture register-phase] " + PHASE_MARKER + phase, flush=True)
            print(line.rstrip(), flush=True)
        if child.wait() != 0:
            raise RuntimeError(f"two-level SfM exited with status {child.returncode}")
    report = json.loads((workspace / "colmap42_two_level_manifest.json").read_text())
    policy.update(
        stage="complete",
        actual_main_map_images=report["main_map_requested_images"],
        registered_images=report["global_bundle_adjustment"]["registered_images"],
        points3D=report["global_bundle_adjustment"]["points3D"],
        report=str(workspace / "colmap42_two_level_manifest.json"),
        elapsed_seconds=time.monotonic() - started,
    )
    record(policy)
    print("[SplatCapture register-phase] " + PHASE_MARKER + "complete", flush=True)


if __name__ == "__main__":
    run(json.loads(sys.argv[1]), sys.argv[2], os.environ.copy())
