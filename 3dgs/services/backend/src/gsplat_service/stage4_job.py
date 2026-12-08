"""One real stage, launched inside the supervisor's process cgroup."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from .config import get_settings
from .database import standalone_session_factory
from .external_protocol import ExternalJobIO
from .image_datasets import prepare_job_source
from .media import sha256_file
from .pipeline import JobCancelled, PipelineRunner
from .presets import resolve_preset
from .stage4_process import write_json
from .stage4_vulkan import verified_vulkan_environment


def execute_stage(plan_path: Path, stage: str):
    settings = get_settings()
    factory = standalone_session_factory()
    plan = json.loads(plan_path.read_text())
    job_id = plan["job_id"]
    root = Path(plan["project"])
    if root != (settings.jobs_dir / job_id).resolve():
        raise ValueError("job plan project path mismatch")
    runner = PipelineRunner(settings, factory)
    if runner._is_cancelled(job_id):
        raise JobCancelled("cancelled before phase execution")
    if hashlib.sha256(Path(plan["script"]).read_bytes()).hexdigest() != plan["script_sha256"]:
        raise ValueError("pipeline changed after admission")
    source_receipt = root / "source/.stage4-source.json"
    if stage == "prepare":
        # All per-job writes are below its own managed workspace. The shared
        # upload is never modified and survives a cancelled reconstruction.
        source_dir = root / "source"
        source_dir.mkdir(parents=True, exist_ok=True)
        if source_receipt.exists():
            source = Path(json.loads(source_receipt.read_text())["path"])
        elif plan["external"]:
            runner._event(job_id, "probing_video", 10, "Downloading source media from the platform", force=True)
            source = ExternalJobIO(settings, factory).download_source(job_id, source_dir)
        else:
            source = prepare_job_source(
                Path(plan["storage"]), settings.upload_dir, source_dir,
                image_dataset=plan["image_dataset"], extension=plan["extension"],
            )
            if not plan["image_dataset"] and plan["upload_sha256"]:
                if sha256_file(source) != plan["upload_sha256"]:
                    raise ValueError("source video changed after upload validation")
        write_json(source_receipt, {"path": str(source), "upload_id": plan["upload_id"]})
    else:
        source = Path(json.loads(source_receipt.read_text())["path"])
    if stage == "compress":
        if settings.splat_transform_gpu != "cpu":
            environment = verified_vulkan_environment(os.environ.get("CUDA_VISIBLE_DEVICES", ""))
            os.environ.update(environment)
            settings.splat_transform_dri_prime = environment["DRI_PRIME"]
            settings.splat_transform_gpu = "0"
        (root / "output").mkdir(parents=True, exist_ok=True)
        runner._run_sog_conversion(job_id, root / "results/model.ply", root / "output/model.sog")
    elif stage == "publish":
        preset = resolve_preset("reconstruction")
        prepared_sog = plan["schema_version"] >= 2
        if not prepared_sog and settings.splat_transform_gpu != "cpu":
            raise ValueError("unleased GPU SOG conversion is forbidden")
        runner._publish_artifacts(job_id, root, "reconstruction", preset, prepared_sog=prepared_sog)
        write_json(root / "output/stage4-published.json", {
            "job_id": job_id, "external": plan["external"], "complete": True,
        })
    else:
        (root / "logs").mkdir(parents=True, exist_ok=True)
        runner._run_pipeline_process(
            job_id,
            ["bash", plan["script"], str(source), str(root)],
            os.environ | {"SCENE_HYBRID_PHASE": stage},
            root / "logs" / f"stage4-{stage}.log", 10000,
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path)
    parser.add_argument("stage")
    args = parser.parse_args()
    execute_stage(args.plan, args.stage)


if __name__ == "__main__":
    main()
