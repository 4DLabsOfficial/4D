import pytest
from sqlalchemy import select
from test_external_protocol import TOKEN, external_request, make_service

from gsplat_service.models import Job, Stage4Admission, Upload
from gsplat_service.stage4_admission import deliver_admissions, record_admission
from gsplat_service.stage4_policy import STAGE5_GPU_POOLS
from gsplat_service.stage4_scheduler import STAGE5_STAGES, SchedulerStore


def store_at(path):
    return SchedulerStore(path, {
        "worldmirror": ("4", "5"), "sfm": ("4", "5"),
        "gsplat": ("0", "1", "2", "3"), "render": tuple(map(str, range(6))),
    })


def test_local_api_transactional_outbox_no_celery(service, auth_headers, tmp_path):
    client, settings, queued = service
    settings.stage4_enabled = True
    factory = client.app.state.session_factory
    with factory() as session:
        session.add(Upload(
            id="a" * 32, owner="researcher", filename="source.mp4", extension=".mp4",
            content_type="video/mp4", size_bytes=100, status="ready",
        ))
        session.commit()
    jobs = []
    for _ in range(2):
        result = client.post("/api/v1/jobs", headers=auth_headers, json={"upload_id": "a" * 32})
        assert result.status_code == 202, result.text
        jobs.append(result.json()["id"])
    assert not queued
    with factory() as session:
        rows = session.scalars(select(Stage4Admission).order_by(Stage4Admission.sequence)).all()
        assert [row.job_id for row in rows] == jobs
        sequences = [row.sequence for row in rows]
    store = store_at(tmp_path / "queue.db")
    assert deliver_admissions(factory, store) == 2
    assert deliver_admissions(factory, store) == 0
    assert [j["sequence"] for j in store.snapshot()["jobs"]] == sequences
    assert store.claim()["job_id"] == jobs[0]


def test_platform_outbox_duplicate_and_cancel_before_dispatch(tmp_path, sample_video):
    client, settings, queued = make_service(tmp_path)
    settings.stage4_enabled = True
    with client:
        body = external_request(sample_video)
        headers = {"Authorization": f"Bearer {TOKEN}"}
        result = client.post("/v1/3dgs/jobs", headers=headers, json=body)
        assert result.json()["accepted"], result.text
        job_id = result.json()["external_job_id"]
        assert client.post("/v1/3dgs/jobs", headers=headers, json=body).json()["accepted"]
        factory = client.app.state.session_factory
        with factory() as session:
            assert len(session.scalars(select(Stage4Admission)).all()) == 1
            job = session.get(Job, job_id)
            job.cancel_requested = True
            job.status = "cancelled"
            session.commit()
        store = store_at(tmp_path / "queue.db")
        assert deliver_admissions(factory, store) == 1
        assert store.claim() is None and not queued


@pytest.mark.parametrize("older_source", ["local", "platform"])
def test_stage5_local_and_platform_share_ordered_gpu_queue(
    tmp_path, sample_video, older_source,
):
    """Both client contracts get the same FIFO and single-card GPU borrowing."""
    client, settings, queued = make_service(tmp_path)
    settings.stage4_enabled = True
    settings.reconstruction_variant = "stage5"
    with client:
        login = client.post("/api/v1/auth/token", json={
            "username": settings.admin_username, "password": settings.admin_password,
        })
        assert login.status_code == 200, login.text
        local_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        factory = client.app.state.session_factory
        with factory() as session:
            session.add(Upload(
                id="a" * 32, owner=settings.admin_username, filename="source.mp4",
                extension=".mp4", content_type="video/mp4", status="ready",
                size_bytes=sample_video.stat().st_size, storage_path=str(sample_video),
            ))
            session.commit()

        jobs = []
        for source in (older_source, "platform" if older_source == "local" else "local"):
            if source == "local":
                response = client.post("/api/v1/jobs", headers=local_headers,
                                       json={"upload_id": "a" * 32})
                assert response.status_code == 202, response.text
                jobs.append(response.json()["id"])
            else:
                response = client.post("/v1/3dgs/jobs",
                                       headers={"Authorization": f"Bearer {TOKEN}"},
                                       json=external_request(sample_video))
                assert response.status_code == 200 and response.json()["accepted"], response.text
                jobs.append(response.json()["external_job_id"])
        assert not queued  # neither contract bypasses the shared stage coordinator
        store = SchedulerStore(tmp_path / "stage5/queue.db", STAGE5_GPU_POOLS)
        assert deliver_admissions(factory, store, stages=STAGE5_STAGES) == 2
        assert deliver_admissions(factory, store, stages=STAGE5_STAGES) == 0
        assert [row["job_id"] for row in store.snapshot()["jobs"]] == jobs

        def finish(claim):
            assert store.finish(claim["job_id"], claim["stage"], claim["token"],
                                process_exited=True, output_manifest={"verified": True})

        prepare = store.claim()
        assert (prepare["job_id"], prepare["stage"]) == (jobs[0], "prepare")
        finish(prepare)
        wm, features = store.claim(), store.claim()
        assert wm["stage"] == "worldmirror" and wm["gpus"] == ["4"]
        assert features["stage"] == "features" and features["gpus"] == ["5"]
        finish(wm)
        finish(features)
        matching = store.claim()
        assert matching["stage"] == "matching"
        finish(matching)
        mapping = store.claim()
        assert (mapping["job_id"], mapping["stage"], mapping["gpus"]) == (
            jobs[0], "mapping", ["4"],
        )
        prepare = store.claim()
        assert (prepare["job_id"], prepare["stage"]) == (jobs[1], "prepare")
        finish(prepare)
        borrowed = store.claim()
        assert (borrowed["job_id"], borrowed["stage"], borrowed["gpus"]) == (
            jobs[1], "worldmirror", ["5"],
        )
        assert store.claim() is None
        finish(mapping)
        training = store.claim()
        assert (training["job_id"], training["stage"], training["gpus"]) == (
            jobs[0], "training", ["0", "1", "2", "3"],
        )
        assert {row["gpu"] for row in store.snapshot()["leases"]} == set("01235")


def test_outbox_rollback_and_delivery_crash_replay(service, tmp_path):
    client, _, _ = service
    factory = client.app.state.session_factory
    with factory() as session:
        session.add(Upload(
            id="a" * 32, owner="researcher", filename="x.mp4", extension=".mp4",
            content_type="video/mp4", size_bytes=1,
        ))
        session.commit()
        job = Job(id="b" * 32, owner="researcher", upload_id="a" * 32, preset="reconstruction")
        record_admission(session, job)
        session.flush()
        session.rollback()
        assert session.get(Job, "b" * 32) is None
        assert session.scalar(select(Stage4Admission)) is None
        job = Job(id="c" * 32, owner="researcher", upload_id="a" * 32, preset="reconstruction")
        row = record_admission(session, job)
        session.commit()
        sequence = row.sequence
    store = store_at(tmp_path / "queue.db")
    store.submit("c" * 32, queue_sequence=sequence)  # process dies before SQL outbox ack
    assert deliver_admissions(factory, store) == 1
    assert len(store.snapshot()["jobs"]) == 1
    with pytest.raises(ValueError, match="cannot change"):
        store.submit("c" * 32, queue_sequence=sequence + 1)
