from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from gsplat_service.config import Settings
from gsplat_service.image_datasets import IMAGE_DATASET_TYPE
from gsplat_service.models import Artifact, ExternalJob, Job, Upload


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reserve_upload(
    client: TestClient,
    headers: dict[str, str],
    video: Path,
) -> dict:
    response = client.post(
        "/api/v1/uploads",
        headers=headers,
        json={
            "filename": video.name,
            "size_bytes": video.stat().st_size,
            "content_type": "video/mp4",
            "sha256": digest(video),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def tus_event(
    hook_type: str,
    upload_id: str,
    size: int,
    headers: dict[str, str],
    offset: int = 0,
) -> dict:
    return {
        "Type": hook_type,
        "Event": {
            "Upload": {
                "ID": "" if hook_type == "pre-create" else upload_id,
                "Size": size,
                "Offset": offset,
                "MetaData": {"uploadId": upload_id},
            },
            "HTTPRequest": {"Header": {"Authorization": [headers["Authorization"]]}},
        },
    }


def test_requires_authentication(service: tuple[TestClient, Settings, list[str]]) -> None:
    client, _, _ = service
    response = client.get("/api/v1/jobs")
    assert response.status_code == 401


def test_serves_mobile_web_bundle(service: tuple[TestClient, Settings, list[str]]) -> None:
    client, _, _ = service
    response = client.get("/app/")
    assert response.status_code == 200
    assert "Splat Capture" in response.text
    assert response.headers["cache-control"] == "no-store, max-age=0"


def test_rejects_unsafe_or_unsupported_upload_names(
    service: tuple[TestClient, Settings, list[str]], auth_headers: dict[str, str]
) -> None:
    client, _, _ = service
    unsafe = client.post(
        "/api/v1/uploads",
        headers=auth_headers,
        json={"filename": "../video.mp4", "size_bytes": 1, "content_type": "video/mp4"},
    )
    assert unsafe.status_code == 422
    unsupported = client.post(
        "/api/v1/uploads",
        headers=auth_headers,
        json={"filename": "payload.sh", "size_bytes": 1, "content_type": "video/mp4"},
    )
    assert unsupported.status_code == 415


def test_tus_upload_to_queued_job_lifecycle(
    service: tuple[TestClient, Settings, list[str]],
    auth_headers: dict[str, str],
    sample_video: Path,
) -> None:
    client, settings, queued = service
    upload = reserve_upload(client, auth_headers, sample_video)
    upload_id = upload["id"]
    assert upload["tus_endpoint"] == "http://testserver/uploads/files/"
    assert upload["tus_metadata"] == {"uploadId": upload_id}

    pre_create = client.post(
        f"/internal/tus/hooks?secret={settings.hook_secret}",
        json=tus_event("pre-create", upload_id, sample_video.stat().st_size, auth_headers),
    )
    assert pre_create.status_code == 200
    assert pre_create.json()["RejectUpload"] is False
    assert "HTTPResponse" not in pre_create.json()
    assert pre_create.json()["ChangeFileInfo"]["ID"] == upload_id

    destination = settings.upload_dir / upload_id
    destination.write_bytes(sample_video.read_bytes())
    post_finish = client.post(
        f"/internal/tus/hooks?secret={settings.hook_secret}",
        json=tus_event(
            "post-finish",
            upload_id,
            sample_video.stat().st_size,
            auth_headers,
            offset=sample_video.stat().st_size,
        ),
    )
    assert post_finish.status_code == 200

    completed = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=auth_headers)
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "ready"
    assert completed.json()["sha256"] == digest(sample_video)
    assert completed.json()["probe"]["width"] == 64
    assert completed.json()["probe"]["height"] == 96

    delayed_post_create = client.post(
        f"/internal/tus/hooks?secret={settings.hook_secret}",
        json=tus_event("post-create", upload_id, sample_video.stat().st_size, auth_headers),
    )
    assert delayed_post_create.status_code == 200
    persisted = client.get(f"/api/v1/uploads/{upload_id}", headers=auth_headers)
    assert persisted.json()["status"] == "ready"

    created_job = client.post(
        "/api/v1/jobs",
        headers=auth_headers,
        # A cached client may still send a retired field.  It is ignored so
        # every new task enters the single current reconstruction pipeline.
        json={"upload_id": upload_id, "preset": "high", "orientation": "auto"},
    )
    assert created_job.status_code == 202, created_job.text
    job = created_job.json()
    assert job["status"] == "queued"
    assert job["preset"] == "reconstruction"
    assert queued == [job["id"]]

    events = client.get(f"/api/v1/jobs/{job['id']}/event-log", headers=auth_headers)
    assert events.status_code == 200
    assert events.json()[0]["stage"] == "queued"

    cancelled = client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=auth_headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    retried = client.post(f"/api/v1/jobs/{job['id']}/retry", headers=auth_headers)
    assert retried.status_code == 202
    assert retried.json()["retry_of_job_id"] == job["id"]
    assert retried.json()["preset"] == "reconstruction"
    assert len(queued) == 2


def test_tus_pre_create_rejects_wrong_size(
    service: tuple[TestClient, Settings, list[str]],
    auth_headers: dict[str, str],
    sample_video: Path,
) -> None:
    client, settings, _ = service
    upload = reserve_upload(client, auth_headers, sample_video)
    response = client.post(
        f"/internal/tus/hooks?secret={settings.hook_secret}",
        json=tus_event("pre-create", upload["id"], sample_video.stat().st_size + 1, auth_headers),
    )
    assert response.status_code == 200
    assert response.json()["RejectUpload"] is True
    assert response.json()["HTTPResponse"]["StatusCode"] == 409


def test_tus_termination_remains_terminal_after_validation(
    service: tuple[TestClient, Settings, list[str]],
    auth_headers: dict[str, str],
    sample_video: Path,
) -> None:
    client, settings, _ = service
    upload = reserve_upload(client, auth_headers, sample_video)
    upload_id = upload["id"]
    size = sample_video.stat().st_size

    pre_create = client.post(
        f"/internal/tus/hooks?secret={settings.hook_secret}",
        json=tus_event("pre-create", upload_id, size, auth_headers),
    )
    assert pre_create.status_code == 200

    destination = settings.upload_dir / upload_id
    destination.write_bytes(sample_video.read_bytes())
    post_finish = client.post(
        f"/internal/tus/hooks?secret={settings.hook_secret}",
        json=tus_event("post-finish", upload_id, size, auth_headers, offset=size),
    )
    assert post_finish.status_code == 200
    completed = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=auth_headers)
    assert completed.status_code == 200
    assert completed.json()["status"] == "ready"

    destination.unlink()
    terminated = client.post(
        f"/internal/tus/hooks?secret={settings.hook_secret}",
        json=tus_event("post-terminate", upload_id, size, auth_headers, offset=size),
    )
    assert terminated.status_code == 200

    # Non-blocking hooks can arrive after the termination event. Neither one
    # may resurrect a deleted upload or restore its storage path.
    for delayed_type in ("post-finish", "post-receive", "post-create"):
        delayed = client.post(
            f"/internal/tus/hooks?secret={settings.hook_secret}",
            json=tus_event(delayed_type, upload_id, size, auth_headers, offset=size),
        )
        assert delayed.status_code == 200

    persisted = client.get(f"/api/v1/uploads/{upload_id}", headers=auth_headers)
    assert persisted.status_code == 200
    assert persisted.json()["status"] == "terminated"
    with client.app.state.session_factory() as session:
        record = session.get(Upload, upload_id)
        assert record is not None
        assert record.storage_path is None

    job = client.post(
        "/api/v1/jobs",
        headers=auth_headers,
        json={"upload_id": upload_id, "preset": "preview", "orientation": "auto"},
    )
    assert job.status_code == 409


def test_artifact_ticket_is_scoped_and_serves_content(
    service: tuple[TestClient, Settings, list[str]], auth_headers: dict[str, str]
) -> None:
    client, settings, _ = service
    upload_id = "a" * 32
    job_id = "b" * 32
    artifact_id = "c" * 32
    artifact_dir = settings.jobs_dir / job_id / "output"
    artifact_dir.mkdir(parents=True)
    model = artifact_dir / "model.sog"
    model.write_bytes(b"sog-content")
    with client.app.state.session_factory() as session:
        session.add(
            Upload(
                id=upload_id,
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
                id=job_id,
                owner="researcher",
                upload_id=upload_id,
                preset="preview",
                status="completed",
                stage="completed",
            )
        )
        session.add(
            Artifact(
                id=artifact_id,
                job_id=job_id,
                kind="mobile_sog",
                filename=model.name,
                path=str(model),
                content_type="application/zip",
                size_bytes=model.stat().st_size,
                sha256=digest(model),
            )
        )
        session.commit()

    access = client.post(f"/api/v1/artifacts/{artifact_id}/access", headers=auth_headers)
    assert access.status_code == 200, access.text
    parts = urlsplit(access.json()["url"])
    content = client.get(f"{parts.path}?{parts.query}")
    assert content.status_code == 200
    assert content.content == b"sog-content"
    assert content.headers["referrer-policy"] == "no-referrer"

    partial = client.get(f"{parts.path}?{parts.query}", headers={"Range": "bytes=0-2"})
    assert partial.status_code == 206
    assert partial.content == b"sog"

    invalid = client.get(f"{parts.path}?ticket=not-a-valid-ticket")
    assert invalid.status_code == 401


def test_completed_local_job_creates_source_video_thumbnail(
    service: tuple[TestClient, Settings, list[str]],
    auth_headers: dict[str, str],
    sample_video: Path,
) -> None:
    client, settings, _ = service
    upload_id = "d" * 32
    job_id = "e" * 32
    job_dir = settings.jobs_dir / job_id
    source = job_dir / "source" / "input.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(sample_video.read_bytes())
    with client.app.state.session_factory() as session:
        session.add(
            Upload(
                id=upload_id,
                owner="researcher",
                filename="input.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=source.stat().st_size,
                status="ready",
                probe_json=json.dumps({"duration_seconds": 1.0}),
            )
        )
        session.add(
            Job(
                id=job_id,
                owner="researcher",
                upload_id=upload_id,
                preset="reconstruction",
                status="completed",
                stage="completed",
                project_path=str(job_dir),
            )
        )
        session.commit()

    access = client.post(
        f"/api/v1/jobs/{job_id}/thumbnail/access",
        headers=auth_headers,
    )
    assert access.status_code == 200, access.text
    parts = urlsplit(access.json()["url"])
    image = client.get(f"{parts.path}?{parts.query}")
    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/jpeg")
    assert image.content.startswith(b"\xff\xd8")

    listed = client.get("/api/v1/jobs", headers=auth_headers)
    artifacts = listed.json()[0]["artifacts"]
    thumbnails = [item for item in artifacts if item["kind"] == "source_thumbnail"]
    assert len(thumbnails) == 1
    assert Path(thumbnails[0]["filename"]).name == "source-thumbnail.jpg"


def test_completed_image_job_previews_individual_rendered_images(
    service: tuple[TestClient, Settings, list[str]],
    auth_headers: dict[str, str],
    sample_video: Path,
) -> None:
    client, settings, _ = service
    upload_id = "8" * 32
    job_id = "9" * 32
    result_dir = settings.jobs_dir / job_id / "results"
    result_dir.mkdir(parents=True)
    (result_dir / "trajectory_color.mp4").write_bytes(sample_video.read_bytes())
    (result_dir / "trajectory_color.json").write_text(json.dumps({
        "fps": 4,
        "encoded_frames": 4,
        "frames": [
            {"image_name": "first.jpg", "encoded_frame_count": 2},
            {"image_name": "second.jpg", "encoded_frame_count": 2},
        ],
    }))
    with client.app.state.session_factory() as session:
        session.add(Upload(
            id=upload_id, owner="researcher", filename="photos.zip",
            extension=".zip", content_type=IMAGE_DATASET_TYPE,
            size_bytes=1, status="ready",
        ))
        session.add(Job(
            id=job_id, owner="researcher", upload_id=upload_id,
            preset="reconstruction", status="completed", stage="completed",
            project_path=str(settings.jobs_dir / job_id),
        ))
        session.commit()

    base = f"/api/v1/jobs/{job_id}/rendered-images"
    inventory = client.get(base, headers=auth_headers)
    assert inventory.status_code == 200, inventory.text
    assert inventory.json() == {"count": 2}
    first = client.get(base + "/0", headers=auth_headers)
    second = client.get(base + "/1", headers=auth_headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["image_name"] == "first.jpg"
    assert second.json()["image_name"] == "second.jpg"
    decoded = [
        base64.b64decode(item.json()["data_url"].split(",", 1)[1])
        for item in (first, second)
    ]
    assert all(image.startswith(b"\xff\xd8") for image in decoded)
    assert decoded[0] != decoded[1]
    assert client.get(base + "/2", headers=auth_headers).status_code == 404
    assert client.get(base).status_code == 401

    with client.app.state.session_factory() as session:
        session.get(Upload, upload_id).content_type = "video/mp4"
        session.commit()
    assert client.get(base, headers=auth_headers).status_code == 409


def test_delete_local_job_removes_shared_upload_retries_and_files(
    service: tuple[TestClient, Settings, list[str]],
    auth_headers: dict[str, str],
    sample_video: Path,
) -> None:
    client, settings, _ = service
    upload_id = "1" * 32
    first_id = "2" * 32
    retry_id = "3" * 32
    upload_path = settings.upload_dir / upload_id
    upload_info = settings.upload_dir / f"{upload_id}.info"
    upload_path.write_bytes(sample_video.read_bytes())
    upload_info.write_text("metadata", encoding="utf-8")
    first_dir = settings.jobs_dir / first_id
    retry_dir = settings.jobs_dir / retry_id
    first_result = first_dir / "results" / "model.ply"
    first_result.parent.mkdir(parents=True)
    first_result.write_bytes(b"ply")
    retry_dir.mkdir(parents=True)
    (retry_dir / "partial.tmp").write_bytes(b"partial")
    artifact_id = "4" * 32

    with client.app.state.session_factory() as session:
        session.add(
            Upload(
                id=upload_id,
                owner="researcher",
                filename="input.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=upload_path.stat().st_size,
                received_bytes=upload_path.stat().st_size,
                status="ready",
                storage_path=str(upload_path),
            )
        )
        session.add(
            Job(
                id=first_id,
                owner="researcher",
                upload_id=upload_id,
                preset="reconstruction",
                status="completed",
                stage="completed",
                project_path=str(first_dir),
            )
        )
        session.add(
            Job(
                id=retry_id,
                owner="researcher",
                upload_id=upload_id,
                retry_of_job_id=first_id,
                preset="reconstruction",
                status="cancelled",
                stage="cancelled",
                project_path=str(retry_dir),
            )
        )
        session.add(
            Artifact(
                id=artifact_id,
                job_id=first_id,
                kind="source_ply",
                filename=first_result.name,
                path=str(first_result),
                content_type="application/octet-stream",
                size_bytes=first_result.stat().st_size,
                sha256=digest(first_result),
            )
        )
        session.commit()

    deleted = client.delete(f"/api/v1/jobs/{first_id}", headers=auth_headers)
    assert deleted.status_code == 200, deleted.text
    body = deleted.json()
    assert body["deleted_job_ids"] == [first_id, retry_id]
    assert body["deleted_upload_id"] == upload_id
    assert body["freed_bytes"] > 0
    assert body["storage_cleanup_pending"] is False
    assert not upload_path.exists()
    assert not upload_info.exists()
    assert not first_dir.exists()
    assert not retry_dir.exists()
    with client.app.state.session_factory() as session:
        assert session.get(Upload, upload_id) is None
        assert session.get(Job, first_id) is None
        assert session.get(Job, retry_id) is None
        assert session.get(Artifact, artifact_id) is None


def test_delete_local_job_rejects_active_upload_group(
    service: tuple[TestClient, Settings, list[str]],
    auth_headers: dict[str, str],
) -> None:
    client, settings, _ = service
    upload_id = "5" * 32
    job_id = "6" * 32
    upload_path = settings.upload_dir / upload_id
    upload_path.write_bytes(b"video")
    with client.app.state.session_factory() as session:
        session.add(
            Upload(
                id=upload_id,
                owner="researcher",
                filename="input.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=upload_path.stat().st_size,
                status="ready",
                storage_path=str(upload_path),
            )
        )
        session.add(
            Job(
                id=job_id,
                owner="researcher",
                upload_id=upload_id,
                preset="reconstruction",
                status="running",
                stage="training",
            )
        )
        session.commit()

    rejected = client.delete(f"/api/v1/jobs/{job_id}", headers=auth_headers)
    assert rejected.status_code == 409
    assert upload_path.is_file()
    with client.app.state.session_factory() as session:
        assert session.get(Job, job_id) is not None


def test_delete_platform_job_removes_a100_state_but_not_cloud_output(
    service: tuple[TestClient, Settings, list[str]],
    auth_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    client, settings, _ = service
    upload_id = "7" * 32
    job_id = "8" * 32
    platform_job_id = "3dgs-platform-delete-test"
    job_dir = settings.jobs_dir / job_id
    (job_dir / "results").mkdir(parents=True)
    (job_dir / "results" / "residual.tmp").write_bytes(b"local residue")
    cloud_output = tmp_path / "platform-model.sog"
    cloud_output.write_bytes(b"cloud-owned")

    with client.app.state.session_factory() as session:
        session.add(
            Upload(
                id=upload_id,
                owner="platform:109",
                filename="source.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=1234,
                status="remote",
            )
        )
        session.add(
            Job(
                id=job_id,
                owner="platform:109",
                upload_id=upload_id,
                preset="reconstruction",
                status="completed",
                stage="completed",
                project_path=str(job_dir),
            )
        )
        session.add(
            ExternalJob(
                platform_job_id=platform_job_id,
                internal_job_id=job_id,
                dataset_id="109",
                dataset_name="cloud dataset",
                output_json=json.dumps({"sog": str(cloud_output)}),
                status="completed",
                callback_status="success",
            )
        )
        session.commit()

    deleted = client.delete(f"/api/v1/jobs/{job_id}", headers=auth_headers)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted_job_ids"] == [job_id]
    assert deleted.json()["freed_bytes"] > 0
    assert not job_dir.exists()
    assert cloud_output.read_bytes() == b"cloud-owned"
    with client.app.state.session_factory() as session:
        assert session.get(Job, job_id) is None
        assert session.get(Upload, upload_id) is None
        assert session.get(ExternalJob, platform_job_id) is None
