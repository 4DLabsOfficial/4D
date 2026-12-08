from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from gsplat_service.config import Settings
from gsplat_service.database import (
    create_database_engine,
    create_session_factory,
    initialize_database,
)
from gsplat_service.models import Job, JobEvent, Upload
from gsplat_service.pipeline import PipelineRunner


@pytest.fixture
def progress(tmp_path):
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'progress.db'}",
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
                owner="test",
                filename="images.zip",
                extension=".zip",
                content_type="application/zip",
                size_bytes=1,
                status="ready",
            )
        )
        session.add(
            Job(
                id="b" * 32,
                owner="test",
                upload_id="a" * 32,
                preset="reconstruction",
                status="running",
                stage="colmap",
            )
        )
        session.commit()
    runner = PipelineRunner(settings, factory)
    runner._event("b" * 32, "colmap", 0, "start", force=True)

    def emit(line):
        # Exercise every counter rather than the UI's normal event throttling.
        runner._last_update = 0
        runner._handle_record("b" * 32, line, 10000)
        with factory() as session:
            job = session.get(Job, "b" * 32)
            event = session.scalars(
                select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.sequence.desc())
            ).first()
            return job.stage_progress, event.message

    def phase(kind, start, end, total, base=0):
        return emit(
            "@@GSPLAT_SFM_PHASE\t"
            + json.dumps(
                {
                    "phase": kind,
                    "label": "SfM",
                    "start": start,
                    "end": end,
                    "total": total,
                    "registered_base": base,
                }
            )
        )

    return emit, phase


def test_matching_index_and_loop_counters_not_elapsed_seconds(progress):
    emit, phase = progress
    phase("features", 0, 5, 1920)
    assert emit("Processed file [960/1920]")[0] == 2.5
    phase("matching", 5, 20, 1920)
    assert emit("Indexing image [960/1920]")[0] == pytest.approx(6.125)
    assert emit("Processing image [960/1920]")[0] == pytest.approx(12.125)
    value, message = emit("Processing image [96/192]")
    assert value == pytest.approx(18.5) and "Loop retrieval 96/192" in message


def test_main_map_denominator_is_400_not_all_1920_and_remaining_uses_base(progress):
    emit, phase = progress
    phase("main_map", 50, 65, 400)
    value, message = emit("Registering image #1831 (num_reg_frames=200)")
    assert value == 57.5 and "200/400" in message
    assert emit("Registering image #3 (num_reg_frames=2)")[0] == 57.5
    phase("registration", 72, 78, 1920, 320)
    assert emit("Registering image #444 (num_reg_frames=1120)")[0] == 75
    phase("bundle_adjustment", 80, 83, 1700)
    value, message = emit("Global bundle adjustment")
    assert value == 80 and "Global bundle adjustment" in message
    assert emit("9000/10000")[0] == 80  # not a training counter


def test_verification_and_undistortion_and_invalid_counter(progress):
    emit, phase = progress
    phase("verification", 37, 45, 1000)
    assert emit("Verifying image pair [500/1000]")[0] == 41
    assert emit("Processing batch [3/4]")[0] == 43
    phase("undistortion", 83, 85, 100)
    assert emit("Undistorting image [50/100]")[0] == 84
    assert emit("Undistorting image [100/100]")[0] == pytest.approx(84.98)
    assert emit("Undistorting image [101/100]")[0] == pytest.approx(84.98)


@pytest.mark.parametrize(
    "payload",
    [
        "not-json",
        "null",
        "[]",
        "{}",
        '{"phase":"main_map","label":"bad","start":NaN,"end":60,"total":20,"registered_base":0}',
        '{"phase":"main_map","label":"bad","start":20,"end":10,"total":20,"registered_base":0}',
        '{"phase":"main_map","label":"bad","start":20,"end":60,"total":20,"registered_base":21}',
    ],
)
def test_malformed_marker_does_not_crash_or_change_progress(progress, payload):
    emit, phase = progress
    phase("main_map", 50, 65, 400)
    assert emit("@@GSPLAT_SFM_PHASE\t" + payload)[0] == 50


def test_training_still_updates_after_sfm_context(progress):
    emit, phase = progress
    phase("main_map", 50, 65, 400)
    emit("@@GSPLAT_EVENT\ttraining\t0\ttrain")
    value, message = emit("loss=0.1 5000/10000")
    assert value == 50 and "5000/10000" in message
