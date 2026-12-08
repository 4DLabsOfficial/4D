"""Immutable execution inputs and concrete artifact checks for the stage DAG."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import sys
import zipfile
from pathlib import Path

from pydantic import SecretStr

from .config import Settings
from .models import Job, Upload
from .stage4_policy import SIX_GPU_POOLS, STAGE5_GPU_POOLS
from .stage4_process import write_json
from .stage4_runtime import StageCommand


def plan_path(settings: Settings, job_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise ValueError("invalid job id")
    return (
        settings.data_root.resolve() / settings.reconstruction_variant / "plans" / f"{job_id}.json"
    )


def create_plan(settings: Settings, job: Job, upload: Upload) -> dict:
    path = plan_path(settings, job.id)
    if path.exists():
        return json.loads(path.read_text())
    script = settings.worldmirror_pipeline_script.resolve(strict=True)
    if script.name != "run_scene_hybrid_experiment.sh":
        raise ValueError("stage4 requires the hybrid phase-aware pipeline")
    if settings.splat_transform_gpu not in {"cpu", "0"}:
        raise ValueError("stage4 SOG must use CPU or isolated adapter 0 within its GPU lease")
    environment = {}
    for name in type(settings).model_fields:
        value = getattr(settings, name)
        if value is not None:
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            environment[f"GSPLAT_{name.upper()}"] = str(value)
    backend_src = str(Path(__file__).resolve().parents[1])
    pools = STAGE5_GPU_POOLS if settings.reconstruction_variant == "stage5" else SIX_GPU_POOLS
    worldmirror_count = 1 if settings.reconstruction_variant == "stage5" else 2
    environment.update(
        PYTHONPATH=backend_src, PYTHONUNBUFFERED="1",
        GPUS=",".join(pools["gsplat"]),
        WORLDMIRROR_GPUS=",".join(pools["worldmirror"][:worldmirror_count]),
        WORLDMIRROR_MAX_FRAMES=("32" if settings.reconstruction_variant == "stage5" else "64"),
        GSPLAT_BATCH_SIZE="2", EFFECTIVE_TRAINING_STEPS="10000",
        SCENE_HYBRID_VARIANT=settings.reconstruction_variant,
        WORLDMIRROR_PYTHON=str(settings.worldmirror_python),
        WORLDMIRROR_REPO=str(settings.worldmirror_repo),
        WORLDMIRROR_MODEL_ROOT=str(settings.worldmirror_model_root),
        SCENE_JOBS_ROOT=str(settings.jobs_dir.resolve()), ROTATION=job.orientation, JOB_ID=job.id,
        SCENE_HYBRID_CACHE_ROOT=str(settings.scene_cache_root.resolve()),
    )
    # Preserve explicit installed toolchain/cache overrides, not ambient GPU assignments.
    for key, value in os.environ.items():
        if key.startswith(("COLMAP42_", "WORLDMIRROR_REFINE_", "WORLDMIRROR_PYCOLMAP_")):
            environment[key] = value
    if settings.scene_quality_profile == "ooosplat-hq":
        environment.update(
            SCENE_QUALITY_PROFILE="ooosplat-hq", DENSE_MAX_EDGE="1920",
            SFM_MAX_IMAGE_SIZE="1600", SFM_MAX_NUM_FEATURES="8192",
            SFM_FALLBACK_CAMERA="SIMPLE_RADIAL", SFM_SMALL_IMAGES_EXHAUSTIVE="1",
        )
        if settings.scene_dense_refinement == "extended":
            # Separate experiment: longer growth, unchanged dense-prior
            # regularizers. Sparse initialization keeps simple_trainer defaults.
            environment["WORLDMIRROR_DENSE_REFINE_STOP"] = "5000"
    plan = {
        "schema_version": 2, "job_id": job.id, "upload_id": upload.id,
        "external": job.external_job is not None,
        "image_dataset": upload.content_type == "application/x-3dgs-image-dataset",
        "extension": upload.extension, "storage": upload.storage_path,
        "upload_sha256": upload.actual_sha256,
        "project": str((settings.jobs_dir / job.id).resolve()),
        "script": str(script), "script_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
        "quality_profile": settings.scene_quality_profile,
        "dense_refinement": settings.scene_dense_refinement,
        "environment": environment,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, plan)
    return plan


def command_for(settings: Settings, claim: dict) -> StageCommand:
    path = plan_path(settings, claim["job_id"])
    plan = json.loads(path.read_text())
    if hashlib.sha256(Path(plan["script"]).read_bytes()).hexdigest() != plan["script_sha256"]:
        raise ValueError("pipeline changed after job admission; use a pinned release worktree")
    environment = plan["environment"].copy()
    if claim["stage"] == "worldmirror":
        stage5 = settings.reconstruction_variant == "stage5"
        pools = STAGE5_GPU_POOLS if stage5 else SIX_GPU_POOLS
        gpus = claim["gpus"]
        if (len(gpus) != (1 if stage5 else 2) or len(set(gpus)) != len(gpus)
                or not set(gpus) <= set(pools["worldmirror"])):
            raise ValueError("invalid WorldMirror GPU lease")
        # The immutable plan holds algorithm settings, not a future GPU lease.
        # Rebind each launch (including plans admitted before this fix) without
        # editing the plan or turning Stage5 into two-card inference.
        environment["WORLDMIRROR_GPUS"] = ",".join(gpus)
    return StageCommand(
        [sys.executable, "-m", "gsplat_service.stage4_job", str(path), claim["stage"]],
        Path(plan["script"]).parent.parent, environment, settings.scene_gpu_lock_file,
    )


def _file(path: Path) -> dict:
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"missing or empty stage artifact: {path}")
    return {"path": str(path), "size_bytes": path.stat().st_size}


def _ply(path: Path) -> dict:
    info = _file(path)
    with path.open("rb") as stream:
        if stream.readline().strip() != b"ply":
            raise ValueError("invalid PLY signature")
        count = 0
        for _ in range(256):
            line = stream.readline(1024)
            if line.startswith(b"element vertex "):
                count = int(line.split()[-1])
            if line.strip() == b"end_header":
                if count <= 0 or not stream.read(1):
                    raise ValueError("empty Gaussian PLY")
                return info | {"gaussians": count}
    raise ValueError("invalid PLY header")


def validate_outputs(settings: Settings, row: dict) -> dict:
    plan = json.loads(plan_path(settings, row["job_id"]).read_text())
    root = Path(plan["project"])
    stage = row["stage"]
    files = []
    if stage == "prepare":
        manifest = json.loads((root / "frames/manifest.json").read_text())
        names = manifest["database_image_order"]
        if len(names) < 2 or len(set(names)) != len(names):
            raise ValueError("invalid prepared image inventory")
        for name in names:
            if Path(name).name != name:
                raise ValueError("unsafe frame name")
            _file(root / "frames/dense" / name)
        if manifest.get("input_kind") == "images" and len(names) != manifest["source_image_count"]:
            raise ValueError("image dataset lost source photographs")
        files = [_file(root / "stage4.prepared"), _file(root / "frames/manifest.json")]
    elif stage == "worldmirror":
        files = [_ply(root / "worldmirror/gaussians.ply")]
        for name in ("cameras.bin", "images.bin"):
            path = root / "worldmirror/sparse/0" / name
            files.append(_file(path))
            with path.open("rb") as stream:
                if struct.unpack("<Q", stream.read(8))[0] < (2 if name == "images.bin" else 1):
                    raise ValueError("WorldMirror camera/view export is incomplete")
    elif stage in {"features", "matching"}:
        receipt = root / "registration/phase.json"
        saved = json.loads(receipt.read_text())
        if saved["phase"] != stage:
            raise ValueError("SfM phase receipt mismatch")
        files = [_file(receipt), _file(root / "registration/database.db")]
    elif stage == "mapping":
        report = json.loads((root / "registration/registration.json").read_text())
        if int(report["registered_images"]) < 2:
            raise ValueError("mapping did not produce a usable camera set")
        error = report.get("mean_reprojection_error")
        if error is not None and not math.isfinite(float(error)):
            raise ValueError("nonfinite mapping geometry")
        files = [_file(root / "registration/registration.json"),
                 _file(root / "stage4.training.env")]
    elif stage == "training":
        for rank in range(4):
            path = root / f"refined/ckpts/ckpt_9999_rank{rank}.pt"
            files.append(_file(path))
            if not zipfile.is_zipfile(path):
                raise ValueError("checkpoint is not a complete PyTorch archive")
    elif stage == "merge":
        files = [_ply(root / "results/model.ply"), _file(root / "results/checkpoint.pt")]
    elif stage == "render":
        summary = json.loads((root / "summary.json").read_text())
        if not summary.get("validation"):
            raise ValueError("full model validation metrics missing")
        from .media import probe_video

        probe_video(root / "results/trajectory_color.mp4", settings.ffprobe_bin)
        files = [_file(root / "summary.json"), _file(root / "results/trajectory_color.mp4")]
    elif stage == "compress":
        path = root / "output/model.sog"
        files = [_file(path)]
        with zipfile.ZipFile(path) as archive:
            if "meta.json" not in archive.namelist() or archive.testzip() is not None:
                raise ValueError("invalid compressed SOG archive")
    elif stage == "publish":
        # Receipts are written only after local registration or platform
        # upload+callback succeeds; the original artifacts remain until ack.
        receipt = json.loads((root / "output/stage4-published.json").read_text())
        if receipt.get("job_id") != row["job_id"]:
            raise ValueError("publication receipt mismatch")
        files = [_file(root / "output/stage4-published.json")]
    else:
        raise ValueError(f"unknown phase: {stage}")
    return {"stage": stage, "files": files, "plan_schema": plan["schema_version"]}
