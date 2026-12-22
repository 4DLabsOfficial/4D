"""Production recapture orchestration; a single joint-SfM/standard-Brush route."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from gsplat_service.config import Settings
from gsplat_service.media import sha256_file
from gsplat_service.recapture_cache import validate_selection
from gsplat_service.recapture_resources import verify_vocabulary
from gsplat_service.schemas import ExternalRecapture
from ooosplat_060_presets import configure_training
from ooosplat_large import ANALYSIS_PYTHON
from ooosplat_pipeline import RENDER_PYTHON, emit
from recapture_best_n import MAX_FRAMES
from recapture_joint_sfm import PROFILE, load, write, retained_reference
from recapture_views import base_timestamps


def prepared_images(directory):
    files = [p for p in Path(directory).iterdir() if p.is_file()]
    if any(p.is_symlink() or p.suffix.lower() == ".webp" for p in files):
        raise ValueError("Recapture photos must be ordinary JPEG or PNG files")
    names = sorted(p for p in files if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if not 2 <= len(names) <= 600:
        raise ValueError("Recapture requires 2-600 JPEG or PNG photos")
    return names


def timeline(base, source, images, selection):
    times = base_timestamps(base, source)
    duration = float(base["duration"])
    if selection:
        records = {row["filename"]: row for row in selection["images"]}
        new_times = [float(records[p.name]["nominal_timestamp_seconds"]) for p in images]
        added_duration = float(selection["original_probe"]["duration"])
    else:
        new_times = [i * .5 for i in range(len(images))]
        added_duration = len(images) * .5
    for index, (path, stamp) in enumerate(zip(images, new_times)):
        times[f"recapture_{index:06d}{path.suffix.lower()}"] = duration + stamp
    return times, duration + added_duration


def main():
    incoming, job_dir = [Path(v).resolve(strict=True) for v in sys.argv[1:]]
    repo = Path(__file__).resolve().parent.parent
    gpu = os.environ["GPU"]
    if gpu not in {str(i) for i in range(8)}:
        raise ValueError("only physical GPUs 0-7 are authorized")
    options = ExternalRecapture.model_validate_json(os.environ["SPLAT_RECAPTURE_REQUEST"])
    settings = Settings(_env_file=None, data_root=Path(os.environ["SPLAT_RECAPTURE_STORAGE"]), recapture_enabled=True)
    retained = validate_selection(settings, options, require_current=False)
    source = Path(retained["project"]).resolve(strict=True)
    base_path = Path(retained["job_directory"]) / "camera-views.json"
    if not base_path.is_file():
        raise ValueError("retained project has no real camera trajectory")
    reference = retained_reference(source)
    required = [reference["database"], *(reference["model"] / n for n in ["cameras.bin", "images.bin", "points3D.bin"])]
    if reference["features"] is not None:
        required.append(reference["features"])
    if any(not p.is_file() for p in required):
        raise ValueError("The original project lacks a complete SfM cache. Reprocess the original data before recapturing.")
    vocabulary = verify_vocabulary(repo, Path(os.environ["SPLAT_RECAPTURE_ENGINES"]))
    started = time.monotonic()
    selection_root = job_dir / "recapture-selection"
    selection = None
    images = incoming
    if incoming.is_file():
        emit("extracting_frames", 0, f"Selecting up to {MAX_FRAMES} frames from the full recapture video")
        subprocess.run([ANALYSIS_PYTHON, str(repo / "scripts/recapture_best_n.py"),
                        str(incoming), str(selection_root), "--main-scripts", str(repo / "scripts"),
                        "--max-frames", str(MAX_FRAMES)], check=True)
        images = selection_root / "images"
        selection = load(selection_root / "manifest.json")
    names = prepared_images(images)
    base = load(base_path)
    timestamps, duration = timeline(base, source, names, selection)
    project = job_dir / "joint-recapture-project"
    project.mkdir(exist_ok=False)
    write(project / "project.json", {"id": job_dir.name, "name": incoming.name,
          "engine": PROFILE, "sourcePath": str(images), "inputType": "images", "quality": "balanced",
          "reshoot": {"sourceProjectPath": str(source), "sourceJobId": options.source_job_id,
                      "sourceDatasetId": options.source_dataset_id}})
    write(project / "state.json", {"stage": "reconstructing", "engine": PROFILE})
    request = job_dir / "joint-recapture-request.json"
    write(request, {"project": str(project), "source_project": str(source), "job_dir": str(job_dir),
          "images": [str(p) for p in names], "video": incoming.is_file(), "timestamps": timestamps,
          "duration": duration, "input_kind": base.get("input_kind", "video"),
          "vocabulary_path": vocabulary["path"],
          "retrieval_cache": str(settings.data_root / "recapture/retrieval-cache")})
    env = os.environ.copy()
    env.update(GPU=gpu, CUDA_VISIBLE_DEVICES=gpu, CUDA_DEVICE_ORDER="PCI_BUS_ID",
               OOOSPLAT_COLMAP_BACKEND="ooosplat-060", OOOSPLAT_LOCAL_BA_PROFILE="caspar-local-v1",
               OMP_NUM_THREADS="8", OPENBLAS_NUM_THREADS="1")
    for key in ["LD_PRELOAD", "LD_LIBRARY_PATH", "OOOSPLAT_BALANCED_MAX_SPLATS",
                "OOOSPLAT_PLAIN_SFM_PROFILE", "OOOSPLAT_PLAIN_INPUT_KIND",
                "OOOSPLAT_CANDIDATE_PROFILE", "OOOSPLAT_MAIN_MAP_MATCHING_PROFILE",
                "OOOSPLAT_LARGE_DATASET_PROFILE", "OOOSPLAT_PROCESSING_PROFILE",
                "OOOSPLAT_LIGHTGLUE_PROFILE", "OOOSPLAT_DYNAMIC_FRAME_PROFILE",
                "OOOSPLAT_DYNAMIC_FRAME_PLAN"]:
        env.pop(key, None)
    budget = configure_training(env, repo, job_dir)
    # Use the already-tested learned-map global selection thresholds. No seed
    # rebuild, forced pose locking, extra source frames or old Gaussian init.
    config = load(env["OOOSPLAT_PIPELINE_CONFIG"])
    config["caspar"].update(minimumKeypoints=1000000, minimumVerifiedMatches=2000000)
    write(env["OOOSPLAT_PIPELINE_CONFIG"], config)
    emit("colmap", 0, "Running joint recapture SfM with SuperPoint and LightGlue (original project is read-only)")
    subprocess.run([RENDER_PYTHON, "-u", str(repo / "scripts/recapture_joint_sfm.py"), str(request)], env=env, check=True)
    result = load(job_dir / "ooosplat-result.json")
    receipt = load(project / "work/colmap/joint-sfm/receipt.json")
    results = job_dir / "results"; results.mkdir(exist_ok=True)
    shutil.copy2(project / "final.ply", results / "model.ply")
    emit("exporting", 2, "Recapture training complete. Rendering the full original and recapture trajectories.")
    subprocess.run([RENDER_PYTHON, str(repo / "scripts/ooosplat_render.py"), str(results / "model.ply"),
                    str(job_dir / "camera-views.json"), str(results / "trajectory_color.mp4")], env=env, check=True)
    metrics = load(results / "trajectory_color.metrics.json")
    write(job_dir / "summary.json", {"algorithm": PROFILE, "quality": "balanced", "iterations": 15000,
          "training_initialization": "sfm", "recapture_feature_family": "superpoint",
          "registered_images": result["registeredImages"], "training_view_images": result["registeredImages"],
          "additional_real_frames": receipt["registered_new_images"], "gaussians": receipt["gaussians"],
          "sfm_points": result["points3d"], "validation": metrics["metrics"], "validation_is_held_out": False,
          "preview": metrics["preview"], "training_budget": budget, "elapsed_seconds": time.monotonic() - started,
          "gpu": int(gpu), "worldmirror_initialization_used": False,
          "supplemental_input_origin": "selected_video_frames" if incoming.is_file() else "images",
          "recapture": {"source_job_id": options.source_job_id, "source_dataset_id": options.source_dataset_id,
              "retention_policy": "original-plus-latest-v1", "source_unchanged": receipt["source_unchanged"],
              "actual_plan": {"reconstruction": "joint_sfm", "training": "sfm"},
              "registered_new_images": receipt["registered_new_images"],
              "normal_parameters_version": PROFILE, "model_sha256": sha256_file(results / "model.ply")},
          "joint_sfm": receipt})
    emit("exporting", 30, "Recapture model and full preview are ready. The original result is unchanged.")


if __name__ == "__main__":
    main()
