from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from gsplat_service.job_timing import stage_timing
from gsplat_service.processing_phases import phase_breakdown


def event(at, phase, kind="timing", stage="colmap"):
    return dict(created_at=at, message=phase, kind=kind, stage=stage)


def test_phase_union_has_no_double_count_and_keeps_fine_phase():
    result = phase_breakdown(
        [(10, 25), (20, 40), (50, 70)],
        [
            event(0, "preparing"),
            event(10, "source_download"),
            event(20, "feature_extraction"),
            event(22, "progress", "stage"),
            event(30, "feature_matching"),
            event(55, "mapping_ba"),
            event(60, "training"),
        ],
    )
    assert {v["stage"]: v["processing_seconds"] for v in result} == {
        "source_download": 10,
        "feature_extraction": 10,
        "feature_matching": 15,
        "mapping_ba": 5,
        "training": 10,
    }
    assert sum(row["processing_seconds"] for row in result) == 50


def test_coarse_history_is_labelled_without_inventing_matcher_times():
    result = phase_breakdown(
        [(10, 70)],
        [
            event(10, "input", "stage", "extracting_frames"),
            event(20, "map", "stage"),
            event(40, "fit", "stage", "training"),
            event(60, "render", "stage", "exporting"),
        ],
    )
    assert [r["stage"] for r in result] == ["frame_selection", "sfm", "training", "preview_export"]
    assert sum(r["processing_seconds"] for r in result) == 60


def test_real_timing_partitions_wait_subtracted_work():
    def dt(t):
        return datetime.fromtimestamp(t, timezone.utc)

    job = SimpleNamespace(id="phase", created_at=dt(0), completed_at=dt(100))
    result = stage_timing(
        job,
        [dict(stage="prepare", started=10, finished=100, status="completed", attempt=1)],
        now=200,
        waits=[dict(started=30, finished=50)],
        events=[event(10, "source_download"), event(40, "training")],
    )
    assert result.processing_seconds == 70
    assert result.waiting_seconds == 30
    assert sum(r.processing_seconds for r in result.stages) == 70
    assert [r.processing_seconds for r in result.stages] == [20, 50]


@pytest.mark.parametrize("bad", [None, "bad", float("nan"), float("inf")])
def test_bad_event_never_breaks_history(bad):
    result = phase_breakdown([(10, 20)], [event(bad, "training")])
    assert result[0]["processing_seconds"] == 10


def test_timing_event_does_not_change_job_progress(service):
    from gsplat_service.models import Job, Upload
    from gsplat_service.pipeline import PipelineRunner

    client, settings, _ = service
    factory = client.app.state.session_factory
    with factory() as db:
        upload = Upload(
            id="phase-upload",
            owner="admin",
            filename="video.mp4",
            extension=".mp4",
            content_type="video/mp4",
            size_bytes=1,
            storage_path="test",
        )
        db.add(upload)
        job = Job(
            id="phase-job",
            owner="admin",
            upload_id=upload.id,
            preset="balanced",
            stage="colmap",
            progress=42,
            stage_progress=38,
        )
        db.add(job)
        db.commit()
    runner = PipelineRunner(settings, factory)
    runner._handle_record(job.id, "@@GSPLAT_TIMING\tfeature_matching", 15000)
    runner._handle_record(job.id, "@@GSPLAT_TIMING\tfeature_matching", 15000)
    runner._handle_record(job.id, "@@GSPLAT_TIMING\tunsafe", 15000)
    with factory() as db:
        saved = db.get(Job, job.id)
        assert (saved.stage, saved.progress, saved.stage_progress) == ("colmap", 42, 38)
        assert saved.event_sequence == 1
