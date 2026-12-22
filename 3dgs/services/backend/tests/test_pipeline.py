from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import select

from gsplat_service.config import Settings
from gsplat_service.database import (
    create_database_engine,
    create_session_factory,
    initialize_database,
)
from gsplat_service.models import Artifact, Job, JobEvent, Upload
from gsplat_service.pipeline import JobCancelled, PipelineRunner, global_progress
from gsplat_service.presets import PRESETS, resolve_preset


def executable(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_stage_progress_mapping_is_monotonic() -> None:
    training_stages = [
        "queued",
        "probing_video",
        "extracting_frames",
        "colmap",
        "validating",
        "training",
        "exporting",
        "completed",
    ]
    preview_stages = [
        "queued",
        "probing_video",
        "extracting_frames",
        "worldmirror",
        "colmap",
        "aligning",
        "training",
        "exporting",
        "completed",
    ]
    for stages in (training_stages, preview_stages):
        values = [global_progress(stage, 100.0) for stage in stages]
        assert values == sorted(values)
        assert values[-1] == 100.0


def test_mobile_service_pins_the_single_selected_algorithm() -> None:
    assert {
        name: (
            preset.fps,
            preset.iterations,
        )
        for name, preset in PRESETS.items()
    } == {
        "reconstruction": (8, 10_000),
    }
    assert (
        PRESETS["reconstruction"].algorithm
        == "worldmirror2-chunks-colmap42-sequential-loop-sim3-"
        "gsplat-default-sh3-multigpu"
    )
    assert PRESETS["reconstruction"].requires_checkpoint
    assert resolve_preset("preview") is PRESETS["reconstruction"]
    assert resolve_preset("high") is PRESETS["reconstruction"]
    assert resolve_preset("standard") is PRESETS["reconstruction"]


def test_worker_runs_worldmirror_and_publishes_direct_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OOOSPLAT_BUILD_RECAPTURE_CACHE", "1")
    pipeline = executable(
        tmp_path / "tools" / "scripts" / "fake-pipeline.sh",
        """#!/usr/bin/env bash
set -Eeuo pipefail
test "$OOOSPLAT_BUILD_RECAPTURE_CACHE" = "0"
project="$2"
mkdir -p "$project/results" "$project/logs"
printf '%s\\n' "$FPS" "$ITERATIONS" "$WORLDMIRROR_PYTHON" > "$project/preset.env"
printf '@@GSPLAT_EVENT\\tprobing_video\\t100\\tprobe ok\\n'
printf '@@GSPLAT_EVENT\\textracting_frames\\t100\\tframes ok\\n'
printf '@@GSPLAT_EVENT\\tworldmirror\\t100\\tworldmirror ok\\n'
printf '@@GSPLAT_EVENT\\tcolmap\\t100\\tcolmap ok\\n'
printf '@@GSPLAT_EVENT\\taligning\\t100\\talign ok\\n'
printf '@@GSPLAT_EVENT\\ttraining\\t100\\ttraining ok\\n'
printf '@@GSPLAT_EVENT\\ttraining\\t92\\tmerging ok\\n'
printf 'fake ply' > "$project/results/model.ply"
printf 'fake checkpoint' > "$project/results/checkpoint.pt"
printf 'fake video' > "$project/results/trajectory_color.mp4"
printf '{"ok":true}\\n' > "$project/summary.json"
printf '@@GSPLAT_EVENT\\texporting\\t100\\texported\\n'
""",
    )
    converter = executable(
        tmp_path / "fake-splat-transform",
        """#!/usr/bin/env bash
set -Eeuo pipefail
test "$DRI_PRIME" = "3"
input="${@: -2:1}"
output="${@: -1}"
cp "$input" "$output"
""",
    )
    data_root = tmp_path / "runtime"
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'worker.db'}",
        data_root=data_root,
        worldmirror_pipeline_script=pipeline,
        splat_transform_bin=str(converter),
        splat_transform_dri_prime="3",
        require_sog=True,
    )
    settings.ensure_directories()
    engine = create_database_engine(settings)
    initialize_database(engine)
    factory = create_session_factory(engine)
    source = settings.upload_dir / "source-video"
    source.write_bytes(b"video")
    with factory() as session:
        session.add(
            Upload(
                id="a" * 32,
                owner="researcher",
                filename="input.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=source.stat().st_size,
                received_bytes=source.stat().st_size,
                status="ready",
                storage_path=str(source),
            )
        )
        session.add(
            Job(
                id="b" * 32,
                owner="researcher",
                upload_id="a" * 32,
                preset="reconstruction",
                orientation="180",
                status="queued",
                stage="queued",
            )
        )
        session.commit()

    runner = PipelineRunner(settings, factory)
    result = runner.run("b" * 32)
    assert result["status"] == "completed"
    with factory() as session:
        job = session.get(Job, "b" * 32)
        assert job is not None
        assert job.status == "completed"
        assert job.progress == 100.0
        artifacts = session.scalars(select(Artifact).where(Artifact.job_id == job.id)).all()
        events = session.scalars(
            select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.id)
        ).all()
        assert [event.progress for event in events] == sorted(event.progress for event in events)
        assert {artifact.kind for artifact in artifacts} == {
            "source_ply",
            "mobile_sog",
            "checkpoint",
            "preview_video",
            "summary",
            "manifest",
        }
        manifest = next(item for item in artifacts if item.kind == "manifest")
        assert Path(manifest.path).is_file()
        manifest_payload = json.loads(Path(manifest.path).read_text(encoding="utf-8"))
        assert (
            manifest_payload["algorithm"]
            == "worldmirror2-chunks-colmap42-sequential-loop-sim3-"
            "gsplat-default-sh3-multigpu"
        )
        assert manifest_payload["pipeline"] == {
            "fps": 8,
            "iterations": 10_000,
        }
        assert manifest_payload["compute_gpus"] == list(range(8))
    assert (data_root / "jobs" / ("b" * 32) / "preset.env").read_text().splitlines() == [
        "8",
        "10000",
        "/data/3dgs/conda_envs/hyworld2/bin/python",
    ]
    assert (
        os.stat(source).st_ino
        == os.stat(data_root / "jobs" / ("b" * 32) / "source" / "input.mp4").st_ino
    )


def test_worker_persists_failures_before_process_start(tmp_path: Path) -> None:
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'worker-failure.db'}",
        data_root=tmp_path / "runtime",
        worldmirror_pipeline_script=tmp_path / "missing-pipeline.sh",
    )
    settings.ensure_directories()
    engine = create_database_engine(settings)
    initialize_database(engine)
    factory = create_session_factory(engine)
    with factory() as session:
        session.add(
            Upload(
                id="d" * 32,
                owner="researcher",
                filename="missing.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=1,
                status="ready",
                storage_path=str(settings.upload_dir / "missing"),
            )
        )
        session.add(
            Job(
                id="e" * 32,
                owner="researcher",
                upload_id="d" * 32,
                preset="preview",
                status="queued",
                stage="queued",
            )
        )
        session.commit()

    runner = PipelineRunner(settings, factory)
    with pytest.raises(Exception, match="uploaded video file is missing"):
        runner.run("e" * 32)

    with factory() as session:
        job = session.get(Job, "e" * 32)
        assert job is not None
        assert job.status == "failed"
        assert job.stage == "failed"
        assert job.error_code == "RECONSTRUCTION_FAILED"
        assert "uploaded video file is missing" in (job.error_message or "")


@pytest.mark.parametrize("relative_dir", ["dataset/input", "colmap/input", "frames/dense"])
@pytest.mark.parametrize("inventory", ["directory", "manifest", "invalid-manifest"])
@pytest.mark.parametrize("record", [
    "Registering image #17 (2)",
    "I20261003 12:31:33 incremental_pipeline.cc:620] Registering image #17 (num_reg_frames=2)",
])
def test_colmap_registration_updates_frame_progress(
    tmp_path: Path, relative_dir, record, inventory,
) -> None:
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'colmap-progress.db'}",
        data_root=tmp_path / "runtime",
    )
    settings.ensure_directories()
    engine = create_database_engine(settings)
    initialize_database(engine)
    factory = create_session_factory(engine)
    project = settings.jobs_dir / ("f" * 32)
    input_dir = project / relative_dir
    input_dir.mkdir(parents=True)
    for index in range(4):
        (input_dir / f"{index:06d}.jpg").write_bytes(b"image")
    (input_dir / "not-an-image.json").write_text("{}")
    if inventory != "directory":
        manifest = project / "frames/manifest.json"
        manifest.parent.mkdir(exist_ok=True)
        manifest.write_text(json.dumps({"database_image_order": [f"{i:06d}.jpg" for i in range(4)]})
                            if inventory == "manifest" else "not-json")

    with factory() as session:
        session.add(
            Upload(
                id="a" * 32,
                owner="researcher",
                filename="input.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=1,
                status="ready",
            )
        )
        session.add(
            Job(
                id="f" * 32,
                owner="researcher",
                upload_id="a" * 32,
                preset="preview",
                status="running",
                stage="colmap",
                project_path=str(project),
            )
        )
        session.commit()

    runner = PipelineRunner(settings, factory)
    runner._event("f" * 32, "colmap", 0.0, "COLMAP", force=True)
    runner._handle_record("f" * 32, record, iterations=10_000)

    with factory() as session:
        job = session.get(Job, "f" * 32)
        assert job is not None
        assert job.stage_progress == 47.5
        event = session.scalars(
            select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.sequence.desc())
        ).first()
        assert event is not None
        assert event.message == "COLMAP registered 2/4 frames"

    # Repeated registration counters / another COLMAP component never lower
    # overall progress. BA and color extraction report activity, not fake time.
    for record in (
        "Registering image #22 (num_reg_frames=1)",
        "Retriangulation and Global bundle adjustment",
        "Extracting colors",
    ):
        runner._handle_record("f" * 32, record, iterations=10_000)
    with factory() as session:
        job = session.get(Job, "f" * 32)
        assert job.stage_progress == 47.5
        assert job.progress == pytest.approx(43.4)
        events = session.scalars(
            select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.sequence)
        ).all()
        assert [e.progress for e in events] == sorted(e.progress for e in events)
        assert events[-2].message == "COLMAP is running global bundle adjustment to optimize cameras and 3D points"
        assert events[-1].message == "COLMAP is extracting 3D point colors"


def test_intermediate_trajectory_rendering_stays_in_training(tmp_path: Path) -> None:
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'trajectory-progress.db'}",
        data_root=tmp_path / "runtime",
    )
    settings.ensure_directories()
    engine = create_database_engine(settings)
    initialize_database(engine)
    factory = create_session_factory(engine)
    with factory() as session:
        session.add(
            Upload(
                id="a" * 32,
                owner="researcher",
                filename="input.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=1,
                status="ready",
            )
        )
        session.add(
            Job(
                id="7" * 32,
                owner="researcher",
                upload_id="a" * 32,
                preset="reconstruction",
                status="running",
                stage="training",
            )
        )
        session.commit()

    runner = PipelineRunner(settings, factory)
    runner._event("7" * 32, "training", 23.3, "Training iteration 6990/30000", force=True)
    runner._handle_record(
        "7" * 32,
        "Running trajectory rendering...",
        iterations=30_000,
    )
    runner._handle_record(
        "7" * 32,
        "loss=0.05:  80%|########  | 24000/30000 [00:00<00:00]",
        iterations=30_000,
    )

    with factory() as session:
        job = session.get(Job, "7" * 32)
        assert job is not None
        assert job.stage == "training"
        assert job.stage_progress == pytest.approx(80.0)
        events = session.scalars(
            select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.sequence)
        ).all()
        assert any(event.message == "Running evaluation and rendering the camera trajectory" for event in events)
        assert events[-1].message == "Training iteration 24000/30000"


def test_sog_conversion_honors_cancellation(tmp_path: Path) -> None:
    converter = executable(
        tmp_path / "slow-splat-transform",
        """#!/usr/bin/env bash
set -Eeuo pipefail
sleep 60
""",
    )
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'sog-cancel.db'}",
        data_root=tmp_path / "runtime",
        splat_transform_bin=str(converter),
    )
    settings.ensure_directories()
    engine = create_database_engine(settings)
    initialize_database(engine)
    factory = create_session_factory(engine)
    job_dir = settings.jobs_dir / ("c" * 32)
    ply = job_dir / "results" / "model.ply"
    ply.parent.mkdir(parents=True)
    ply.write_bytes(b"ply")
    with factory() as session:
        session.add(
            Upload(
                id="a" * 32,
                owner="researcher",
                filename="input.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=1,
                status="ready",
            )
        )
        session.add(
            Job(
                id="c" * 32,
                owner="researcher",
                upload_id="a" * 32,
                preset="preview",
                status="running",
                stage="exporting",
                cancel_requested=True,
                project_path=str(job_dir),
            )
        )
        session.commit()

    runner = PipelineRunner(settings, factory)
    with pytest.raises(JobCancelled):
        runner._run_sog_conversion("c" * 32, ply, job_dir / "output" / "model.sog")
