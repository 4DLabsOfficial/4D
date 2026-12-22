"""Experimental App adapter around hash-pinned OOOSplat 0.6 / OOOBrush 1.0.

No WorldMirror, gsplat training, camera filters or custom reconstruction gates.
RGBA masks/color preparation and training presets are upstream 0.6 code.
Additional code below reports progress and produces App preview artifacts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from ooosplat_060_presets import configure_training, validate_no_bridge_result
from ooosplat_060_runtime import BACKEND as BACKEND_060
from ooosplat_060_runtime import ROOT as RUNTIME_060_ROOT
from ooosplat_060_runtime import UPSTREAM
from ooosplat_engine import (
    BA_PROFILE_060,
    BA_PROFILE_VARIABLE,
    BACKEND_VARIABLE,
    SFM_PROFILE,
    SFM_PROFILE_VARIABLE,
    ba_configuration,
    colmap_configuration,
    sfm_configuration,
    verify_colmap,
)
from ooosplat_geometry_runtime import verify_geometry_runtime
from ooosplat_large import (
    ANALYSIS_PYTHON,
)
from ooosplat_large import (
    PROFILE as LARGE_PROFILE,
)
from ooosplat_large import (
    PROFILE_VARIABLE as LARGE_PROFILE_VARIABLE,
)
from ooosplat_large import (
    configuration as large_dataset_configuration,
)
from ooosplat_large import (
    progress_message as large_dataset_progress,
)
from ooosplat_matching import (
    MAIN_MAP_IMAGES,
    MATCHING_PROFILE,
    MATCHING_PROFILE_VARIABLE,
    matching_configuration,
)
from ooosplat_multicamera import (
    PHOTO_PROFILE,
    PHOTO_PROFILE_VARIABLE,
    photo_camera_selection,
)
from ooosplat_multicamera import PROFILE as MULTICAMERA_PROFILE
from ooosplat_multicamera import PROFILE_VARIABLE as MULTICAMERA_PROFILE_VARIABLE
from ooosplat_routing import PROFILE as PROCESSING_PROFILE
from ooosplat_routing import PROFILE_VARIABLE as PROCESSING_PROFILE_VARIABLE
from ooosplat_routing import configuration as processing_configuration
from ooosplat_sharp_frames import INITIAL_LIMIT
from ooosplat_video_preprocess import MODE_VARIABLE as VIDEO_MODE_VARIABLE
from ooosplat_video_preprocess import configuration as video_configuration
from ooosplat_video_preprocess import (
    configure_environment as configure_video_environment,
)

CLI = RUNTIME_060_ROOT / "splatstudio"
PYCOLMAP = "/data/3dgs/toolchains/colmap4-ceres-cudss/venv/bin/python"
RENDER_PYTHON = "/data/3dgs/venvs/worldmirror-refine/bin/python"
EVENT = re.compile(r"^\s*([\d.]+)% (\w+): (.*)$")
PHASES = {
    "Created": ("probing_video", 0, 5),
    "ProbingVideo": ("probing_video", 0, 5),
    "PlanningFrames": ("extracting_frames", 5, 7),
    "ExtractingFrames": ("extracting_frames", 7, 20),
    "ExtractingFeatures": ("colmap", 20, 32),
    "Matching": ("colmap", 32, 45),
    "Reconstructing": ("colmap", 45, 58),
    "ValidatingReconstruction": ("validating", 58, 60),
    "TrainingSplats": ("training", 60, 98),
    "Exporting": ("exporting", 98, 100),
}
NATIVE_PHASE_MESSAGES = {
    "Created": "Preparing the project",
    "ProbingVideo": "Inspecting the input",
    "PlanningFrames": "Planning frame selection",
    "ExtractingFrames": "Preparing input frames",
    "ExtractingFeatures": "Extracting features with COLMAP CUDA",
    "Matching": "Matching features with COLMAP CUDA",
    "Reconstructing": "Reconstructing camera poses",
    "ValidatingReconstruction": "Validating the reconstruction",
    "TrainingSplats": "Training Gaussian splats",
}


def input_geometry_metadata(source: Path, *, video_mode: str | None = None) -> dict:
    """Share by default; automatically adapt incompatible photo dimensions."""
    images = source.is_dir()
    camera_profile = os.environ.get(MULTICAMERA_PROFILE_VARIABLE) if images else None
    camera_selection = photo_camera_selection(source, camera_profile) if images else {
        "profile": None, "reason": "video-shared-default",
    }
    multicamera = camera_selection["profile"] == MULTICAMERA_PROFILE
    settings = video_configuration(
        "off" if images else video_mode or os.environ.get(VIDEO_MODE_VARIABLE, "both")
    )
    return {
        "input_kind": "images" if images else "video",
        "multicamera_profile": MULTICAMERA_PROFILE if multicamera else None,
        "photo_geometry_profile": PHOTO_PROFILE if images and not multicamera else None,
        "camera_intrinsics_policy": "independent-per-image" if multicamera else "shared-single-camera",
        "camera_intrinsics_selection": camera_selection,
        "camera_undistortion_requested": images or bool(settings["geometry_profile"]),
        "video_preprocess": settings,
        "input_geometry": (
            "original per-image dimensions and intrinsics; no forced shared camera"
            if multicamera else "original photo dimensions; shared camera intrinsics; paired undistortion"
            if images else (
                "paired COLMAP-undistorted video frames and pinhole cameras; shared calibration"
                if settings["geometry_profile"] else "original video frame geometry; shared camera intrinsics"
            )
        ),
    }


def configure_input_geometry(environment: dict[str, str], geometry: dict) -> None:
    """Keep calibration and undistortion independent, without leaking photo flags."""
    if geometry["input_kind"] == "images":
        # A production pool shares its defaults across both upload types.
        # Photos use the same scorer without the video decoder/manifest.
        environment.pop("OOOSPLAT_DYNAMIC_FRAME_PROFILE", None)
        environment.pop("OOOSPLAT_DYNAMIC_FRAME_PLAN", None)
    for variable, key in (
        (MULTICAMERA_PROFILE_VARIABLE, "multicamera_profile"),
        (PHOTO_PROFILE_VARIABLE, "photo_geometry_profile"),
    ):
        if geometry[key]:
            environment[variable] = geometry[key]
        else:
            environment.pop(variable, None)


def algorithm_label(quality, *, multicamera, main_map_limit=None, upstream_small=False,
                    video_clarity=False, video_undistorted=False, photo_undistorted=False):
    if multicamera:
        prefix = f"ooosplat-two-level-{main_map_limit}" if main_map_limit else "ooosplat"
        return f"{prefix}-multicamera-undistorted-colmap421-ooobrush10-{quality}"
    if photo_undistorted:
        prefix = f"ooosplat-two-level-{main_map_limit}" if main_map_limit else "ooosplat"
        return f"{prefix}-shared-photo-undistorted-colmap421-ooobrush10-{quality}"
    if video_clarity or video_undistorted:
        prefix = f"ooosplat-two-level-{main_map_limit}" if main_map_limit else "ooosplat"
        preparation = "clarity-undistorted" if video_clarity and video_undistorted else (
            "clarity" if video_clarity else "undistorted"
        )
        return f"{prefix}-video-{preparation}-colmap421-ooobrush10-{quality}"
    if main_map_limit:
        return f"ooosplat-two-level-{main_map_limit}-colmap-simple-radial-ooobrush10-{quality}"
    prefix = "ooosplat-upstream" if upstream_small else "ooosplat-adaptive-matching"
    return f"{prefix}-colmap-simple-radial-ooobrush10-{quality}"


def pycolmap_environment(environment: dict[str, str]) -> dict[str, str]:
    """Use the installed native COLMAP ABI only for reading its cameras.

    Keep these loader overrides out of Brush, Conda COLMAP and PyTorch.
    """
    exported = environment.copy()
    exported["LD_LIBRARY_PATH"] = (
        "/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/lib:"
        "/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/thirdparty:"
        "/data/3dgs/conda_envs/colmap4/lib:"
        "/data/3dgs/conda_envs/gsplat-ppisp/lib:"
        "/data/3dgs/conda_envs/gsplat-ppisp/targets/x86_64-linux/lib"
    )
    exported["LD_PRELOAD"] = "/data/3dgs/conda_envs/colmap4/lib/libcrypto.so.3"
    return exported


def emit(stage: str, percent: float, message: str) -> None:
    print(
        f"@@GSPLAT_EVENT\t{stage}\t{max(0, min(100, percent)):.2f}\t{message}",
        flush=True,
    )


def emit_timing(phase: str) -> None:
    print(f"@@GSPLAT_TIMING\t{phase}", flush=True)


def matching_progress_message(job_dir: Path) -> str:
    """Describe the active route without parsing the upstream display locale."""
    label = "Feature matching (automatic routing)"
    labels = {
        "exhaustive_matcher": "Exhaustive matching",
        "sequential_matcher": "Sequential and loop matching",
        "vocab_tree_matcher": "Vocabulary-tree matching",
    }
    # Fixed upstream layout; don't recursively scan thousands of source photos.
    for path in sorted((job_dir / "ooosplat").glob("*/work/colmap/splatcapture-matching.json")):
        try:
            policy = json.loads(path.read_text())
            label = labels.get(policy.get("selected_command"), label)
        except (OSError, ValueError, AttributeError):
            continue  # A status message must never fail a reconstruction.
    for path in sorted((job_dir / "ooosplat").glob("*/work/colmap/splatcapture-processing.json")):
        try:
            commands = json.loads(path.read_text())["commands"]
            matcher = next(c for c in reversed(commands) if c["command"].endswith("_matcher"))
            if matcher["route"] == "upstream-small":
                label = {"exhaustive_matcher": "Exhaustive matching", "sequential_matcher": "Sequential matching"}.get(
                    matcher["command"], label
                )
        except (OSError, ValueError, KeyError, StopIteration, TypeError):
            continue
    return f"COLMAP CUDA: {label}"


def main() -> None:
    source, job_dir = [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
    gpu = int(os.environ["GPU"])
    quality = os.environ.get("OOOSPLAT_QUALITY", "balanced")
    if quality not in {"fast", "balanced", "high"}:
        raise ValueError("unknown official OOOSplat quality")
    quality_label = {"fast": "Fast", "balanced": "Standard", "high": "Detailed"}[quality]
    if gpu not in range(8):
        raise ValueError("only physical GPUs 0-7 are authorized")
    repo = Path(__file__).resolve().parent.parent
    pin = subprocess.check_output(
        ["git", "-C", str(repo / "third_party/ooosplat"), "rev-parse", "HEAD"],
        text=True,
    ).strip()
    if pin != UPSTREAM:
        raise RuntimeError("unexpected upstream source revision")
    started = time.monotonic()
    engines = job_dir / "ooosplat-engines"
    engines.mkdir()
    for name in ("ffmpeg", "ffprobe"):
        executable = shutil.which(name)
        if not executable:
            raise RuntimeError(f"missing {name}")
        (engines / name).symlink_to(executable)
    for name in ("colmap", "brush_app"):
        destination = engines / ("linux/colmap/bin/colmap" if name == "colmap"
                                 else "linux/brush/brush_app")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.symlink_to(repo / "scripts/ooosplat_engine.py")
    command = [
        str(Path(os.environ.get("OOOSPLAT_CLI", str(CLI))).resolve()),
        "--engine-dir",
        str(engines),
        "generate",
        str(source),
        "--projects-root",
        str(job_dir / "ooosplat"),
        "--quality",
        quality,
    ]
    env = os.environ.copy()
    from ooosplat_plain_sfm import (
        VARIABLE as PLAIN_SFM_VARIABLE,
        configure_environment as configure_plain,
        needs_continuation,
        progress_message as plain_progress,
    )
    geometry = input_geometry_metadata(source)
    video_profile = configure_video_environment(
        env, video=not source.is_dir(), script=str(repo / "scripts/ooosplat_video_quality.py")
    )
    configure_input_geometry(env, geometry)
    env.update(
        CUDA_DEVICE_ORDER="PCI_BUS_ID",
        CUDA_VISIBLE_DEVICES=str(gpu),
        RUST_LOG="error",
        OMP_NUM_THREADS="8",
        OPENBLAS_NUM_THREADS="1",
    )
    # This branch always pairs the new CLI with its hash-locked 0.6 engines.
    # Seed/thread/matching overrides remain disabled on the small-input route;
    # legacy inherited parents can still use the old wrapper backend.
    env[BACKEND_VARIABLE] = BACKEND_060
    # Pass the same budget to the pinned native BA dispatcher and Python wrappers.
    env.setdefault("OOOSPLAT_MAIN_MAP_IMAGES", str(MAIN_MAP_IMAGES))
    photo_plan = None
    if geometry["input_kind"] == "images":
        if not env.get(PLAIN_SFM_VARIABLE):
            raise RuntimeError("photo reconstruction requires the configured video SfM profile")
        photo_input = job_dir / "photo-best-n"
        photo_manifest = job_dir / "photo-frame-plan.json"
        emit("extracting_frames", 0, "Selecting photos with Sharp Frames Best-N")
        emit_timing("frame_selection")
        subprocess.run(
            [ANALYSIS_PYTHON, str(repo / "scripts/ooosplat_photo_frames.py"),
             str(source), str(photo_input), str(photo_manifest)],
            env=env, check=True,
        )
        photo_plan = json.loads(photo_manifest.read_text())
        command[command.index("generate") + 1] = str(photo_input)
    plain_profile=configure_plain(env,video=not source.is_dir(),photos=photo_plan is not None)
    env.setdefault(SFM_PROFILE_VARIABLE, SFM_PROFILE)
    env.setdefault(MATCHING_PROFILE_VARIABLE, MATCHING_PROFILE)
    env[BA_PROFILE_VARIABLE] = BA_PROFILE_060
    env.setdefault(LARGE_PROFILE_VARIABLE, LARGE_PROFILE)
    env.setdefault(PROCESSING_PROFILE_VARIABLE, PROCESSING_PROFILE)
    geometry_runtime = None
    if geometry["camera_undistortion_requested"]:
        geometry_runtime = verify_geometry_runtime(env, repo)
    training_budget = configure_training(env, repo, job_dir)
    colmap_backend = verify_colmap(colmap_configuration(env))
    from ooosplat_brush_export import configuration as brush_export_configuration
    brush_export = brush_export_configuration(env)
    sfm_profile = sfm_configuration(env)
    matching_profile = matching_configuration(env)
    ba_profile = ba_configuration(env)
    large_profile = large_dataset_configuration(env)
    processing_profile = processing_configuration(env)
    from ooosplat_lightglue import configuration as lightglue_configuration

    lightglue_profile = lightglue_configuration(env)
    for name in (
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
    ):
        env.pop(name, None)
    dynamic_plan = None
    if env.get("OOOSPLAT_DYNAMIC_FRAME_PROFILE"):
        frame_profile = env["OOOSPLAT_DYNAMIC_FRAME_PROFILE"]
        if source.is_dir() or frame_profile not in {
            "motion-budget-2000-v1", "sharp-frames-best-n-2000-v1",
        }:
            raise ValueError("dynamic frame profile is only valid for experimental video jobs")
        # The selected frame helper already ranks clarity. The existing
        # count-preserving local-clarity overlay may shift source indices by
        # two frames, breaking the exact manifest/main-map timeline contract.
        for key in ("OOOSPLAT_VIDEO_CLARITY_PROFILE", "OOOSPLAT_VIDEO_CLARITY_SCRIPT",
                    "OOOSPLAT_VIDEO_CLARITY_PYTHON"):
            env.pop(key, None)
        video_profile["clarity_profile"] = frame_profile
        expected_cli = env.get("OOOSPLAT_DYNAMIC_CLI_SHA256")
        if not expected_cli or hashlib.sha256(Path(command[0]).read_bytes()).hexdigest() != expected_cli:
            raise RuntimeError("dynamic frame experiment requires its verified patched CLI")
        dynamic_plan = job_dir / "dynamic-frame-plan.json"
        sharp_frames = frame_profile == "sharp-frames-best-n-2000-v1"
        helper = "ooosplat_sharp_frames.py" if sharp_frames else "ooosplat_dynamic_frames.py"
        emit("extracting_frames", 0,
             f"Selecting up to {INITIAL_LIMIT} frames with Sharp Frames Best-N; bridge backfill is disabled" if sharp_frames
             else "Analyzing motion and sharpness in the source video; bridge backfill is disabled")
        subprocess.run(
            [ANALYSIS_PYTHON, str(repo / "scripts" / helper),
             str(source), str(dynamic_plan)],
            check=True, env=env,
        )
        env["OOOSPLAT_DYNAMIC_FRAME_PLAN"] = str(dynamic_plan)
    (job_dir / "ooosplat-command.json").write_text(
        json.dumps(
            {
                "upstream": UPSTREAM,
                "command": command,
                "gpu": gpu,
                "core_modules": (
                    "upstream matching/Brush presets; Linux health and explicit video/photo preparation overlays"
                ),
                "engine_health_profile": "linux-cuda-leased-gpu-v1",
                "quality": quality,
                **geometry,
                "geometry_runtime": geometry_runtime,
                "training_budget": training_budget,
                "matching_gpu_policy": {
                    "mode": "single-owned-card",
                    "configured_pool": str(gpu),
                    "scope": "all matching commands; actual physical GPU in engine log",
                    "cuda_local_index": 0,
                    "single_database_process": True,
                },
                "colmap_backend": colmap_backend,
                "sfm_profile": sfm_profile,
                "matching_profile": matching_profile,
                "ba_profile": ba_profile,
                "large_dataset_profile": large_profile,
                "processing_policy": processing_profile,
                "main_map_matching_profile": env.get("OOOSPLAT_MAIN_MAP_MATCHING_PROFILE"),
                "lightglue_rescue_profile": lightglue_profile,
                "ordinary_sfm_profile": plain_profile,
                "photo_frame_plan": photo_plan,
                "dynamic_frame_plan": json.loads(dynamic_plan.read_text()) if dynamic_plan else None,
                "profile_activation": (
                    f"SfM/matching/two-level overrides only above {MAIN_MAP_IMAGES} actual prepared images; "
                    "CUDA SIFT and official 0.6 automatic BA selection retained on both routes"
                ),
                "alpha_decoder": (
                    "upstream 0.6 binary mask >=128/32768; full Alpha/raw RGB retained for training"
                ),
            },
            indent=2,
        )
        + "\n"
    )
    emit("extracting_frames", 0, f"Running OOOSplat {quality_label}: COLMAP + Brush")
    if geometry["camera_intrinsics_selection"]["reason"] == "mixed-image-dimensions":
        emit("probing_video", 2, "Image dimensions differ. Using per-image intrinsics without changing the source images.")
    stdout = job_dir / "ooosplat-result.json"
    with stdout.open("x") as output:
        process = subprocess.Popen(
            command,
            env=env,
            stdout=output,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            # Keep upstream alive until our cancellation handler can enumerate
            # its engine process groups. Otherwise parent/group SIGTERM races
            # reparent COLMAP before enumeration and leave a running orphan.
            start_new_session=True,
        )

        def stop(signum, _frame):
            if process.poll() is not None:
                raise SystemExit(128 + signum)
            # Upstream owns engine-specific process groups. Stop only the
            # descendants of this CLI, including Brush's container wrapper.
            rows = subprocess.check_output(["ps", "-eo", "pid=,ppid=,pgid="], text=True)
            descendants = {process.pid}
            parsed = [tuple(map(int, row.split())) for row in rows.splitlines()]
            for _ in parsed:
                expanded = descendants | {pid for pid, parent, _ in parsed if parent in descendants}
                if expanded == descendants:
                    break
                descendants = expanded
            groups = {
                group for pid, _, group in parsed if pid in descendants and group != os.getpgrp()
            }
            for group in groups:
                try:
                    os.killpg(group, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
            raise SystemExit(128 + signum)

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        last_update, last_phase = 0.0, None
        for line in process.stderr:
            print(line.rstrip(), flush=True)
            if '@@SPLATCAPTURE_PLAIN_PHASE\t' in line:
                detail = line.split('@@SPLATCAPTURE_PLAIN_PHASE\t', 1)[1].strip().split()[0]
                fine = {"features": "feature_extraction", "matching": "feature_matching",
                        "verification": "geometry_verification", "native-main": "mapping_ba",
                        "known-pose-seed": "mapping_ba", "mapper": "mapping_ba",
                        "triangulation": "mapping_ba", "bundle-adjustment": "mapping_ba",
                        "recapture-cache": "sfm_cache"}.get(detail)
                if fine: emit_timing(fine)
                work=plain_progress(line,job_dir)
                if work is not None:emit('colmap',*work)
            matched = EVENT.match(line)
            if (
                matched
                and matched[2] in PHASES
                and (matched[2] != last_phase or time.monotonic() - last_update > 2)
            ):
                stage, start, end = PHASES[matched[2]]
                if matched[2] != last_phase:
                    emit_timing({"Created": "preparing", "ProbingVideo": "preparing",
                        "PlanningFrames": "frame_selection", "ExtractingFrames": "frame_selection",
                        "ExtractingFeatures": "feature_extraction", "Matching": "feature_matching",
                        "Reconstructing": "mapping_ba", "ValidatingReconstruction": "validation",
                        "TrainingSplats": "training", "Exporting": "preview_export"}[matched[2]])
                progress = (float(matched[1]) - start) * 100 / (end - start)
                # COLMAP's subphases share one App stage. Preserve their own
                # official work ranges instead of showing features as 100% SfM.
                if stage == "colmap":
                    progress = (float(matched[1]) - 20) * 100 / 38
                # Native export isn't App SOG/MP4 publishing completion yet.
                if stage != "exporting":
                    native_message = matched[3]
                    message = NATIVE_PHASE_MESSAGES[matched[2]]
                    if matching_profile is not None and matched[2] == "Matching":
                        message = matching_progress_message(job_dir)
                    if large_profile is not None and matched[2] == "Reconstructing":
                        active_phase = plain_progress(native_message,job_dir) if plain_profile is not None else None
                        if active_phase is None:active_phase=large_dataset_progress(native_message, job_dir)
                        if active_phase is not None:
                            progress, message = active_phase
                    emit(stage, progress, message)
                last_update, last_phase = time.monotonic(), matched[2]
        if process.wait() != 0:
            raise RuntimeError(f"upstream OOOSplat exited with status {process.returncode}")
    result = json.loads(stdout.read_text())
    project = Path(result["projectPath"]).resolve(strict=True)
    if not project.is_relative_to(job_dir):
        raise RuntimeError("unexpected upstream project directory")
    no_bridge_validation = None
    if dynamic_plan is not None:
        no_bridge_validation = validate_no_bridge_result(
            result, json.loads((project / "state.json").read_text()),
            json.loads(dynamic_plan.read_text())["selected_count"],
        )
    if photo_plan is not None and result["inputImages"] != photo_plan["selected_count"]:
        raise ValueError("native input does not match the selected photo inventory")
    results = job_dir / "results"
    results.mkdir()
    shutil.copy2(result["finalPly"], results / "model.ply")
    emit("exporting", 3, "Brush model exported. Rendering a preview of the real camera trajectory.")
    camera_file = job_dir / "camera-views.json"
    geometry_diagnostics = job_dir / "sfm-diagnostics.json"
    diagnostic_args = (
        [str(geometry_diagnostics)]
        if env.get("OOOSPLAT_MAIN_MAP_MATCHING_PROFILE") == "exhaustive-then-sequential-v1"
        else []
    )
    subprocess.run(
        [
            PYCOLMAP,
            str(repo / "scripts/ooosplat_cameras.py"),
            str(project),
            str(source),
            str(camera_file),
            *diagnostic_args,
        ],
        check=True,
        env=pycolmap_environment(env),
    )
    from ooosplat_lease import slot
    with slot("preview_export", env):
        subprocess.run(
            [
                RENDER_PYTHON,
                str(repo / "scripts/ooosplat_render.py"),
                str(results / "model.ply"),
                str(camera_file),
                str(results / "trajectory_color.mp4"),
            ],
            check=True,
            env=env,
        )
    inspection = json.loads((results / "trajectory_color.metrics.json").read_text())
    mapping_policies = [
        json.loads(path.read_text())
        for path in sorted(project.glob("work/colmap/splatcapture-mapping.json"))
    ]
    processing_policies = [
        json.loads(path.read_text())
        for path in sorted(project.glob("work/colmap/splatcapture-processing.json"))
    ]
    upstream_small = bool(processing_policies) and all(
        command["route"] == "upstream-small"
        for policy in processing_policies
        for command in policy["commands"]
    )
    executed_plain_profile = plain_profile if needs_continuation(result["inputImages"]) else None
    summary = {
        "algorithm": algorithm_label(
            quality,
            multicamera=bool(geometry["multicamera_profile"]),
            main_map_limit=large_profile["main_map_max_images"] if mapping_policies else None,
            upstream_small=upstream_small,
            video_clarity=bool(video_profile["clarity_profile"]),
            video_undistorted=bool(video_profile["geometry_profile"]),
            photo_undistorted=bool(geometry["photo_geometry_profile"]),
        ),
        **geometry,
        "geometry_runtime": geometry_runtime,
        "training_budget": training_budget,
        "ordinary_sfm_profile": executed_plain_profile,
        "photo_frame_plan": photo_plan,
        "bridge_backfill_validation": no_bridge_validation,
        "dynamic_frame_plan": json.loads(dynamic_plan.read_text()) if dynamic_plan else None,
        "video_quality_receipts": [
            json.loads(path.read_text()) for path in sorted(project.rglob("video-quality.json"))
        ],
        "undistortion_receipts": [
            json.loads(path.read_text())
            for path in sorted(project.rglob("splatcapture-undistorted.json"))
        ],
        "upstream_commit": UPSTREAM,
        "quality": quality,
        "runtime_cpu_budget": {
            "sfm_slots": env.get("SPLAT_RUNTIME_SFM_SLOTS"),
            "threads_per_sfm_process": env.get("SPLAT_RUNTIME_SFM_THREADS"),
        },
        "iterations": {"fast": 8000, "balanced": 15000, "high": 30000}[quality],
        "sfm_acceleration": (
            "COLMAP 4.2.1 CUDA SIFT extraction/matching; upstream 0.6 "
            + ("execution-probed Caspar local GPU BA / thresholded Caspar global BA"
               if env.get("OOOSPLAT_LOCAL_BA_PROFILE") == "caspar-local-v1"
               else "Ceres CPU / thresholded, execution-probed Caspar global BA")
        ),
        "local_ba_profile": env.get("OOOSPLAT_LOCAL_BA_PROFILE"),
        "colmap_backend": colmap_backend,
        "sfm_profile": None if upstream_small else sfm_profile,
        "matching_profile": None if upstream_small else matching_profile,
        "ba_profile": ba_profile,
        "large_dataset_profile": None if upstream_small else large_profile,
        "processing_policy": processing_profile,
        "processing_policies": processing_policies,
        "sfm_geometry_diagnostics": (
            json.loads(geometry_diagnostics.read_text()) if diagnostic_args else None
        ),
        "lightglue_rescue_profile": lightglue_profile,
        "mapping_policies": mapping_policies,
        "main_first_receipts": [
            json.loads(path.read_text())
            for path in sorted(project.glob("work/colmap/splatcapture-main-first/receipt.json"))
        ],
        "matching_policies": [
            json.loads(path.read_text())
            for path in sorted(project.rglob("splatcapture-matching.json"))
        ],
        "alpha_decoder": "upstream 0.6 native binary SfM mask, raw RGB/full Alpha Brush targets",
        "brush_runtime": {
            "version": "1.0.0", "commit": "866a7d65b4d6a591ba0d52a88f8b20ea3465c1e5",
            "binary_sha256": brush_export["sha256"] if brush_export else colmap_backend["brush_sha256"],
            "upstream_binary_sha256": colmap_backend["brush_sha256"],
            "export_memory_fix": brush_export,
            "export_attempts": (
                json.loads((project / "work/brush/splatcapture-export-recovery.json").read_text())
                if (project / "work/brush/splatcapture-export-recovery.json").is_file() else []
            ),
            "presets": "upstream config/pipeline-optimization.json; no custom growth overrides",
            "training_budget_profile": training_budget["profile"],
            "balanced_configured_max_splats": training_budget["brush_profiles"]["balanced"]["maxSplats"],
            "max_splats_note": "official budget may be raised to the initial SfM point count",
            "mip_export": "upstream 3D filter baked into PLY; no custom 2D viewer filter",
            "actual_training_state": json.loads((project / "state.json").read_text())["brushTraining"],
        },
        "ba_060_receipts": [
            json.loads(path.read_text()) for path in sorted(project.rglob("splatcapture-ba-060.json"))
        ],
        "worldmirror_initialization_used": False,
        "worldmirror_frames": 0,
        "training_initialization": "sfm",
        "training_dataset": "ooosplat-brush-colmap",
        "additional_real_frames": result["inputImages"],
        "registered_images": result["registeredImages"],
        "training_view_images": result["registeredImages"],
        "sfm_points": result["points3d"],
        "gaussians": result["splatCount"],
        "upstream_duration_seconds": result["durationMs"] / 1000,
        "elapsed_seconds": time.monotonic() - started,
        "warning": result.get("warning"),
        "validation": inspection["metrics"],
        "validation_is_held_out": False,
        "validation_note": (
            "fitted training cameras at max edge 952; NOT held-out; "
            "gsplat rendering only, Brush training"
        ),
        "preview": inspection["preview"],
        "gpu": gpu,
    }
    if executed_plain_profile is not None:
        receipt=json.loads((project/'work/colmap/splatcapture-plain-sfm/receipt.json').read_text())
        if receipt.get('status')!='complete' or receipt['registered_images']!=result['registeredImages']:
            raise ValueError('Native result does not bind the completed ordinary SfM model')
        if photo_plan is not None:
            camera_variant = "multi-intrinsics" if geometry["multicamera_profile"] else "shared-intrinsics"
            summary["algorithm"] = f"photo-best-n-main{MAIN_MAP_IMAGES}-superpoint-lightglue-{camera_variant}-colmap421-brush-{quality}"
        else:
            summary['algorithm']=f'main{MAIN_MAP_IMAGES}-superpoint-lightglue-colmap421-brush-'+quality
        summary['ordinary_sfm_receipt']=receipt
        if env.get("OOOSPLAT_BUILD_RECAPTURE_CACHE") == "1":
            from ooosplat_plain_cache import finalize as finalize_plain_cache
            summary['recapture_cache_compatibility']=finalize_plain_cache(project)
        summary['elapsed_seconds']=time.monotonic()-started
    (job_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    emit("exporting", 30, "The model, metrics, and full-trajectory preview are ready")


if __name__ == "__main__":
    main()
