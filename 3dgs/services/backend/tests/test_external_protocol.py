from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from gsplat_service.api import create_app
from gsplat_service.config import Settings
from gsplat_service.external_protocol import ExternalJobIO, validate_external_request
from gsplat_service.models import ExternalJob, Job, Upload
from gsplat_service.schemas import ExternalJobRequest

TOKEN = "external-test-token-that-is-long-enough-123456"


@pytest.fixture(autouse=True)
def isolate_mock_queue_from_real_broker(monkeypatch):
    # These API tests enqueue fixture IDs, not actual Celery work. A queued
    # cancellation must not try to contact the workstation's absent Redis.
    from gsplat_service.celery_app import celery_app

    monkeypatch.setattr(celery_app.control, "revoke", lambda *args, **kwargs: None)


def external_request(video: Path, *, job_id: str = "3dgs_104_test_001") -> dict:
    return {
        "job_id": job_id,
        "dataset_id": 104,
        "dataset_name": "scene_001",
        "source_type": "three_dgs",
        "source_format": "video_mp4",
        "algorithm": {"profile": "scene_reconstruction_v1", "rotation": "auto"},
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
        "input": {
            "type": "presigned_get_files",
            "files": [
                {
                    "role": "source_video",
                    "relative_path": "source/video.mp4",
                    "object_key": "customers/10/raw/video.mp4",
                    "url": "http://storage.test/source.mp4?signature=exact",
                    "method": "GET",
                    "headers": {"X-Signed": "input"},
                    "content_type": "video/mp4",
                    "file_size": video.stat().st_size,
                    "content_md5": hashlib.md5(
                        video.read_bytes(), usedforsecurity=False
                    ).hexdigest(),
                    "required": True,
                }
            ],
        },
        "upload": {
            "url": "http://platform.test/api/3dgs/jobs/3dgs_104_test_001/upload-urls",
            "method": "POST",
            "headers": {
                "Authorization": "Bearer callback-token",
                "Content-Type": "application/json",
            },
        },
        "callback": {
            "url": "http://platform.test/api/3dgs/jobs/3dgs_104_test_001/callback",
            "method": "POST",
            "headers": {
                "Authorization": "Bearer callback-token",
                "Content-Type": "application/json",
            },
        },
    }


def make_service(tmp_path: Path) -> tuple[TestClient, Settings, list[str]]:
    queued: list[str] = []
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'external.db'}",
        data_root=tmp_path / "runtime",
        jwt_secret="test-secret-with-enough-entropy-0123456789",
        admin_password="test-password",
        hook_secret="test-hook-secret",
        require_sog=True,
        external_integration_enabled=True,
        external_api_token=TOKEN,
        platform_api_base_url="http://platform.test/api",
    )
    app = create_app(settings, enqueue_job=lambda value: queued.append(value) or f"task-{value}")
    return TestClient(app), settings, queued


def test_production_request_accepts_absolute_http_urls(sample_video: Path) -> None:
    settings = Settings(environment="production", external_integration_enabled=True)
    request = ExternalJobRequest.model_validate(external_request(sample_video))

    validate_external_request(settings, request)


def test_disabled_recapture_hides_existing_source_and_rejects_new_recapture(tmp_path, sample_video):
    from test_recapture_cache import fixture
    from gsplat_service.recapture_cache import latest, promote

    client, settings, queued = make_service(tmp_path)
    fixture(settings, "prior")
    promote(settings, "prior")
    assert not settings.recapture_enabled
    headers = {"Authorization": f"Bearer {TOKEN}"}
    route = "/v1/3dgs/datasets/300/recapture-source"
    with client:
        assert client.get(route).status_code == 401
        response = client.get(route, headers=headers).json()
        assert not response["available"] and "source_job_id" not in response
        body = external_request(sample_video)
        body["recapture"] = dict(source_job_id="prior", source_dataset_id=300)
        assert not client.post("/v1/3dgs/jobs", json=body, headers=headers).json()["accepted"]
        assert not queued
        assert latest(settings, 300)["source_job_id"] == "prior"


def test_recapture_uses_existing_auth_and_keeps_ordinary_submission(tmp_path, sample_video):
    from test_recapture_cache import fixture
    from gsplat_service.recapture_cache import promote

    client, settings, queued = make_service(tmp_path)
    settings.recapture_enabled = True
    fixture(settings, 'completed-source')
    promote(settings, 'completed-source')
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with client:
        route = '/v1/3dgs/datasets/300/recapture-source'
        assert client.get(route).status_code == 401
        capability = client.get(route, headers=headers).json()
        assert capability['source_job_id'] == 'completed-source'
        assert capability['available'] and 'project' not in capability
        assert not client.get('/v1/3dgs/datasets/301/recapture-source',headers=headers).json()['available']
        ordinary = external_request(sample_video,job_id='ordinary-compatible')
        assert client.post('/v1/3dgs/jobs',json=ordinary,headers=headers).json()['accepted']
        supplement = external_request(sample_video,job_id='new-rec-nested')
        supplement['recapture'] = dict(source_job_id='completed-source',source_dataset_id=300)
        accepted = client.post('/v1/3dgs/jobs',json=supplement,headers=headers).json()
        assert accepted['accepted']
        assert client.post('/v1/3dgs/jobs',json=supplement,headers=headers).json()['external_job_id'] == accepted['external_job_id']
        assert len(queued) == 2
        for index,change in enumerate([{'source_job_id':'missing'}, {'source_dataset_id':104}, {'source_dataset_id':301}]):
            invalid = dict(supplement,job_id='invalid-'+str(index))
            invalid['recapture'] = {**supplement['recapture'],**change}
            response = client.post('/v1/3dgs/jobs',json=invalid,headers=headers)
            assert not response.json()['accepted']
        assert len(queued) == 2


def test_external_job_authentication_and_idempotency(tmp_path: Path, sample_video: Path) -> None:
    client, _, queued = make_service(tmp_path)
    with client:
        body = external_request(sample_video)
        assert client.post("/v1/3dgs/jobs", json=body).status_code == 401
        first = client.post(
            "/v1/3dgs/jobs",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=body,
        )
        assert first.status_code == 200, first.text
        assert first.json()["accepted"] is True
        duplicate = client.post(
            "/v1/3dgs/jobs",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=body,
        )
        assert duplicate.status_code == 200
        assert duplicate.json()["external_job_id"] == first.json()["external_job_id"]
        assert len(queued) == 1
        with client.app.state.session_factory() as session:
            external = session.get(ExternalJob, body["job_id"])
            assert external is not None
            job = session.get(Job, external.internal_job_id)
            upload = session.get(Upload, job.upload_id if job else "")
            assert job is not None and job.status == "queued"
            assert upload is not None and upload.status == "remote"
            assert upload.storage_path is None


@pytest.mark.parametrize("lookup", ["contract", "internal"])
def test_platform_progress_is_authenticated_read_only(
    tmp_path: Path, sample_video: Path, lookup: str,
) -> None:
    client, settings, queued = make_service(tmp_path)
    body = external_request(sample_video)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with client:
        accepted = client.post("/v1/3dgs/jobs", headers=headers, json=body).json()
        internal_id = accepted["external_job_id"]
        lookup_id = body["job_id"] if lookup == "contract" else internal_id
        path = "/v1/3dgs/jobs/" + lookup_id
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/v1/3dgs/jobs/unknown", headers=headers).status_code == 404
        before = (tmp_path / "external.db").read_bytes()
        snapshot = client.get(path, headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        progress_body = snapshot.json()
        assert progress_body.pop("created_at")
        assert progress_body.pop("started_at") is None
        assert progress_body.pop("completed_at") is None
        assert progress_body == {
            "job_id": body["job_id"], "dataset_id": 104, "external_job_id": internal_id,
            "status": "queued", "stage": "queued", "stage_label": "Waiting for GPU", "progress": 0.0,
            "stage_progress": 0.0, "gpu_index": None, "quality": "balanced",
            "processing_seconds": None, "timing": None,
            "error_code": None, "error_message": None,
            "error_display_code": None, "error_retryable": None,
        }
        assert (tmp_path / "external.db").read_bytes() == before
        assert len(queued) == 1, "Polling must never enqueue or redispatch"
        with client.app.state.session_factory() as session:
            job = session.get(Job, internal_id)
            assert job is not None
            job.status = "running"
            job.stage = "training"
            job.progress = 68.25
            job.stage_progress = 25
            job.gpu_index = 0
            job.created_at = datetime.fromtimestamp(100, timezone.utc)
            job.completed_at = datetime.fromtimestamp(180, timezone.utc)
            session.commit()
        from gsplat_service.stage4_policy import SIX_GPU_POOLS
        from gsplat_service.stage4_scheduler import SchedulerStore

        store = SchedulerStore(settings.data_root / "stage4" / "queue.db", SIX_GPU_POOLS)
        store.submit(internal_id)
        with store.transaction() as db:
            db.execute("UPDATE stage_runs SET started=110,finished=145,status='completed' "
                       "WHERE job_id=? AND stage='prepare'", (internal_id,))
        snapshot = client.get(path, headers=headers).json()
        assert snapshot["status"] == "running"
        assert snapshot["stage"] == "training"
        assert snapshot["stage_label"] == "3DGS training"
        assert snapshot["timing"]["current_phase"] is None
        assert snapshot["progress"] == 68.25
        assert snapshot["stage_progress"] == 25
        assert snapshot["gpu_index"] == 0
        assert snapshot["processing_seconds"] == 35
        assert snapshot["timing"]["waiting_seconds"] == 45
        assert snapshot["timing"]["total_seconds"] == 80
        assert len(queued) == 1
        assert "request_json" not in snapshot and "artifacts" not in snapshot
        assert "signature=exact" not in json.dumps(snapshot)
        assert "callback-token" not in json.dumps(snapshot)

        from gsplat_service.models import JobEvent
        with client.app.state.session_factory() as session:
            job = session.get(Job, internal_id)
            job.stage = "colmap"
            job.completed_at = None
            session.add(JobEvent(job_id=internal_id, sequence=99, kind="timing", stage="colmap",
                                 progress=68.25, message="main_mapping_ba",
                                 created_at=datetime.fromtimestamp(120, timezone.utc)))
            session.commit()
        with store.transaction() as db:
            db.execute("UPDATE stage_runs SET finished=NULL,status='running' "
                       "WHERE job_id=? AND stage='prepare'", (internal_id,))
        snapshot = client.get(path, headers=headers).json()
        assert (snapshot["stage"], snapshot["progress"], snapshot["stage_progress"]) == ("colmap", 68.25, 25.0)
        assert snapshot["timing"]["current_phase"] == {
            "stage": "main_mapping_ba", "label": snapshot["stage_label"],
        }
        assert snapshot["stage_label"] == next(row["label"] for row in snapshot["timing"]["stages"]
                                               if row["stage"] == "main_mapping_ba")


def test_platform_can_cancel_queued_job_idempotently(
    tmp_path: Path,
    sample_video: Path,
) -> None:
    client, _, _ = make_service(tmp_path)
    body = external_request(sample_video, job_id="3dgs_109_cancel_queued")
    cancel_body = {
        "job_id": body["job_id"],
        "dataset_id": body["dataset_id"],
        "reason": "Dataset deleted",
    }
    with client:
        accepted = client.post(
            "/v1/3dgs/jobs",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=body,
        ).json()
        path = f"/v1/3dgs/jobs/{body['job_id']}/cancel"
        assert client.post(path, json=cancel_body).status_code == 401

        blank_reason = client.post(
            path,
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={**cancel_body, "reason": "   "},
        )
        assert blank_reason.status_code == 422

        mismatch = client.post(
            path,
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={**cancel_body, "job_id": "different-job"},
        )
        assert mismatch.status_code == 400
        wrong_dataset = client.post(
            path,
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={**cancel_body, "dataset_id": 110},
        )
        assert wrong_dataset.status_code == 409

        cancelled = client.post(
            path,
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=cancel_body,
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["accepted"] is True
        assert cancelled.json()["status"] == "cancelled"
        assert cancelled.json()["external_job_id"] == accepted["external_job_id"]

        duplicate = client.post(
            path,
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=cancel_body,
        )
        assert duplicate.status_code == 200
        assert duplicate.json()["status"] == "cancelled"

        with client.app.state.session_factory() as session:
            external = session.get(ExternalJob, body["job_id"])
            job = session.get(Job, accepted["external_job_id"])
            assert external is not None and external.status == "cancelled"
            assert external.request_json is None
            assert job is not None and job.status == "cancelled"
            assert job.cancel_requested is True


def test_platform_cancel_marks_running_job_for_worker_shutdown(
    tmp_path: Path,
    sample_video: Path,
) -> None:
    client, _, _ = make_service(tmp_path)
    body = external_request(sample_video, job_id="3dgs_109_cancel_running")
    with client:
        accepted = client.post(
            "/v1/3dgs/jobs",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=body,
        ).json()
        with client.app.state.session_factory() as session:
            job = session.get(Job, accepted["external_job_id"])
            assert job is not None
            job.status = "running"
            job.stage = "training"
            job.progress = 72.5
            session.commit()

        response = client.post(
            f"/v1/3dgs/jobs/{body['job_id']}/cancel",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "job_id": body["job_id"],
                "dataset_id": body["dataset_id"],
                "reason": "Dataset deleted",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "cancel_requested"

        with client.app.state.session_factory() as session:
            external = session.get(ExternalJob, body["job_id"])
            job = session.get(Job, accepted["external_job_id"])
            assert external is not None and external.status == "cancel_requested"
            assert external.request_json is None
            assert job is not None and job.status == "running"
            assert job.stage == "training"
            assert job.progress == 72.5
            assert job.cancel_requested is True


def test_admin_job_monitor_includes_local_and_platform_jobs(
    tmp_path: Path,
    sample_video: Path,
) -> None:
    client, _, _ = make_service(tmp_path)
    with client:
        body = external_request(sample_video, job_id="3dgs_109_monitor_test")
        accepted = client.post(
            "/v1/3dgs/jobs",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=body,
        )
        assert accepted.status_code == 200

        token = client.post(
            "/api/v1/auth/token",
            json={"username": "admin", "password": "test-password"},
        )
        assert token.status_code == 200
        headers = {"Authorization": f"Bearer {token.json()['access_token']}"}

        local_upload = Upload(
            id="a" * 32,
            owner="admin",
            filename="local.mp4",
            extension=".mp4",
            content_type="video/mp4",
            size_bytes=1,
            status="ready",
        )
        local_job = Job(
            id="b" * 32,
            owner="admin",
            upload_id=local_upload.id,
            preset="reconstruction",
        )
        with client.app.state.session_factory() as session:
            session.add_all([local_upload, local_job])
            session.commit()

        response = client.get("/api/v1/admin/jobs", headers=headers)
        assert response.status_code == 200, response.text
        jobs = response.json()
        by_id = {job["id"]: job for job in jobs}
        assert by_id[local_job.id]["source"] == "local"
        platform = by_id[accepted.json()["external_job_id"]]
        assert platform["source"] == "platform"
        assert platform["owner"] == "platform:104"
        assert platform["platform_job_id"] == body["job_id"]
        assert platform["platform_dataset_id"] == "104"
        assert platform["platform_dataset_name"] == "scene_001"


def test_platform_bridge_fetches_processing_job_server_side(
    tmp_path: Path,
    sample_video: Path,
    monkeypatch,
) -> None:
    client, _, queued = make_service(tmp_path)
    body = external_request(sample_video)
    calls: list[tuple[str, dict[str, str]]] = []

    class PlatformClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers):
            calls.append((url, headers))
            return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr("gsplat_service.api.httpx.Client", PlatformClient)
    with client:
        response = client.post(
            "/api/v1/platform/datasets/104/processing-job",
            headers={"Authorization": "Bearer platform-user-token"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["accepted"] is True
        assert response.json()["platform_job_id"] == body["job_id"]
        assert len(queued) == 1
        assert calls == [
            (
                "http://platform.test/api/app/3dgs/datasets/104/processing-job",
                {
                    "Authorization": "Bearer platform-user-token",
                    "Content-Type": "application/json",
                },
            )
        ]


@pytest.mark.parametrize("ooosplat", [False, True])
def test_cloud_download_output_upload_and_callback(
    tmp_path: Path,
    sample_video: Path,
    monkeypatch,
    ooosplat,
) -> None:
    client, settings, _ = make_service(tmp_path)
    if ooosplat:
        from gsplat_service.ooosplat_experiment import ExperimentQueue
        queue = ExperimentQueue(settings.data_root / "ooosplat-full/queue")
        client.app.state.enqueue_job = queue.enqueue
    body = external_request(sample_video)
    uploaded: dict[str, bytes] = {}
    callback_bodies: list[dict] = []

    class CloudClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @contextmanager
        def stream(self, method, url, headers):
            assert method == "GET"
            assert url == body["input"]["files"][0]["url"]
            assert httpx.Headers(headers)["X-Signed"] == "input"
            assert httpx.Headers(headers)["Accept-Encoding"] == "identity"
            yield httpx.Response(
                200,
                content=sample_video.read_bytes(),
                request=httpx.Request(method, url),
            )

        def request(self, method, url, headers, json=None, content=None):
            request = httpx.Request(method, url)
            if url.endswith("/upload-urls"):
                assert json["job_id"] == body["job_id"]
                assert {item["role"] for item in json["outputs"]} == {
                    "gaussian_ply",
                    "gaussian_sog",
                    "preview_video",
                }
                files = []
                for item in json["outputs"]:
                    files.append(
                        {
                            "role": item["role"],
                            "relative_path": item["relative_path"],
                            "object_key": f"customers/10/derived/{item['relative_path']}",
                            "url": f"http://storage.test/output/{item['role']}",
                            "method": "PUT",
                            "headers": {"X-Signed": item["role"]},
                            "content_type": item["content_type"],
                            "required": True,
                        }
                    )
                return httpx.Response(
                    200,
                    json={
                        "accepted": True,
                        "job_id": body["job_id"],
                        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                        "upload_token": "short-token",
                        "files": files,
                    },
                    request=request,
                )
            if method == "PUT":
                uploaded[url.rsplit("/", 1)[-1]] = b"".join(content)
                return httpx.Response(200, request=request)
            if url.endswith("/callback"):
                callback_bodies.append(json)
                return httpx.Response(200, json={"accepted": True}, request=request)
            raise AssertionError((method, url))

    monkeypatch.setattr("gsplat_service.external_protocol.httpx.Client", CloudClient)
    with client:
        accepted = client.post(
            "/v1/3dgs/jobs",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=body,
        ).json()
        internal_id = accepted["external_job_id"]
        io = ExternalJobIO(settings, client.app.state.session_factory)
        destination = settings.jobs_dir / internal_id / "source" / "input.mp4"
        io.download_video(internal_id, destination)
        assert destination.read_bytes() == sample_video.read_bytes()

        result_dir = settings.jobs_dir / internal_id / "results"
        output_dir = settings.jobs_dir / internal_id / "output"
        result_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        ply = result_dir / "model.ply"
        sog = output_dir / "model.sog"
        preview = result_dir / "trajectory_color.mp4"
        ply.write_bytes(b"ply-model")
        sog.write_bytes(b"sog-model")
        preview.write_bytes(b"mp4-preview")
        summary_path = settings.jobs_dir / internal_id / "summary.json"
        summary_path.write_text(json.dumps({
            "algorithm": "worldmirror2-colmap42-gsplat-default-sh3",
            "training_initialization": "worldmirror",
            "worldmirror_frames": 32,
            "additional_real_frames": 120,
            "registered_images": 140,
            "training_view_images": 138,
            "independent_sfm": {"registered_images": 140, "registration_ratio": 140 / 152},
            "worldmirror_alignment": {"inliers": 28},
            "gaussians": 1500000,
            "elapsed_seconds": 9999,
            "validation": {"psnr": 29.123, "ssim": 0.9234, "lpips": 0.121},
        }), encoding="utf-8")
        if ooosplat:
            summary = json.loads(summary_path.read_text())
            summary.update(algorithm="ooosplat-original-brush", training_initialization="sfm",
                           worldmirror_initialization_used=False, worldmirror_frames=0,
                           additional_real_frames=152, validation_is_held_out=False)
            summary.pop("worldmirror_alignment")
            summary_path.write_text(json.dumps(summary))
        now = datetime.now(timezone.utc)
        created = now - timedelta(seconds=1000)
        with client.app.state.session_factory() as session:
            job = session.get(Job, internal_id)
            job.created_at = created
            job.started_at = now - timedelta(seconds=880)
            job.project_path = str(summary_path.parent)
            session.commit()
        ledger = settings.data_root / ("ooosplat-full" if ooosplat else "stage5") / "queue.db"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(ledger) as db:
            db.execute("CREATE TABLE IF NOT EXISTS stage_runs "
                       "(job_id TEXT, stage TEXT, status TEXT, "
                       "attempt INTEGER, started REAL, finished REAL)")
            # Overlapping Mirror/SfM execution counts once; idle gaps do not.
            intervals = [("mirror", 120, 180), ("sfm", 150, 210),
                         ("training", 400, 500), ("publishing", 600, 620)]
            if ooosplat:
                assert len(queue.pending()) == 1
                intervals = []
                db.execute("UPDATE stage_runs SET status='completed', started=?, finished=? "
                           "WHERE job_id=?", (created.timestamp() + 400,
                                             created.timestamp() + 610, internal_id))
            for stage, start, finish in intervals:
                db.execute("INSERT INTO stage_runs VALUES (?, ?, 'completed', 1, ?, ?)",
                           (internal_id, stage, created.timestamp() + start,
                            created.timestamp() + finish))
        if ooosplat:
            from gsplat_service.ooosplat_experiment import OOOSplatPreset
            from gsplat_service.pipeline import PipelineRunner
            preset = OOOSplatPreset(fps=8, iterations=15000)
            PipelineRunner(settings, client.app.state.session_factory, preset_override=preset) \
                ._publish_artifacts(internal_id, summary_path.parent, "reconstruction", preset,
                                    prepared_sog=True)
        else:
            io.publish(
                internal_id,
                {"gaussian_ply": ply, "gaussian_sog": sog, "preview_video": preview},
                started_at=now - timedelta(seconds=880),
                summary_path=summary_path,
            )

        assert uploaded == {
            "gaussian_ply": b"ply-model",
            "gaussian_sog": b"sog-model",
            "preview_video": b"mp4-preview",
        }
        assert callback_bodies[0]["status"] == "success"
        assert len(callback_bodies[0]["outputs"]) == 3
        metrics = callback_bodies[0]["metrics"]
        assert metrics["metrics_schema_version"] == 2
        assert metrics["algorithm_path"] == ("sfm_only" if ooosplat else "worldmirror_sfm")
        assert metrics["validation_scope"] == (
            "fitted_training_views" if ooosplat else "real_sfm_views"
        )
        if ooosplat:
            assert metrics["algorithm_version"] == "ooosplat-original-brush"
        assert metrics["psnr"] == 29.123
        assert metrics["ssim"] == 0.9234
        assert metrics["lpips"] == 0.121
        assert metrics["training_views"] == 138
        assert metrics["input_images"] == metrics["input_frame_count"] == 152
        assert metrics["sfm_registered_images"] == 140
        assert metrics["sfm_registration_ratio"] == 140 / 152
        if not ooosplat:
            assert metrics["alignment_inliers"] == 28
        assert metrics["gaussians"] == metrics["gaussian_count"] == 1500000
        assert metrics["processing_seconds"] == 210
        assert metrics["timing"]["basis"] == "stage_interval_union"
        assert metrics["duration_sec"] > 800
        assert "elapsed_seconds" not in metrics
        with client.app.state.session_factory() as session:
            external = session.scalar(
                select(ExternalJob).where(ExternalJob.internal_job_id == internal_id)
            )
            assert external is not None
            assert external.status == "completed"
            assert external.request_json is None
        io.purge_workspace(settings.jobs_dir / internal_id)
        token = client.post("/api/v1/auth/token", json={
            "username": "admin", "password": "test-password",
        }).json()["access_token"]
        jobs = client.get("/api/v1/admin/jobs", headers={
            "Authorization": f"Bearer {token}",
        }).json()
        persisted = next(job for job in jobs if job["id"] == internal_id)["result_summary"]
        assert persisted["psnr"] == metrics["psnr"]
        assert persisted["algorithm_path"] == metrics["algorithm_path"]
        assert persisted["elapsed_seconds"] == 210
