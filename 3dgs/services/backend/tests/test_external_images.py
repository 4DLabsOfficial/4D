"""The platform's image ZIP contract reuses the local dataset worker unchanged."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import stat
import zipfile
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from PIL import Image
from test_external_protocol import TOKEN, external_request, make_service

from gsplat_service.external_protocol import ExternalJobIO, ExternalProtocolError
from gsplat_service.image_datasets import IMAGE_DATASET_TYPE, MIN_NEW_RECONSTRUCTION_PHOTOS
from gsplat_service.models import ExternalJob, Job, Upload
from gsplat_service.ooosplat_experiment import ExperimentQueue, OOOSplatPreset
from gsplat_service.pipeline import PipelineRunner
from gsplat_service.schemas import ExternalJobRequest


def make_image_archive(archive, count):
    with zipfile.ZipFile(archive, "w") as bundle:
        for index in range(1, count + 1):
            color = (20, 40, 60, 128) if index == 1 else (60, 40, 20, 255)
            stream = io.BytesIO()
            Image.new("RGBA", (64, 48), color).save(stream, "PNG")
            bundle.writestr(f"scene/images/{index:06d}.png", stream.getvalue())
        bundle.writestr("Thumbs.db", b"metadata, not a training image")
        bundle.writestr("__MACOSX/._000001.png", b"not a training image")
    return archive


@pytest.fixture
def image_archive(tmp_path):
    return make_image_archive(tmp_path / "photos.zip", MIN_NEW_RECONSTRUCTION_PHOTOS)


def image_request(archive: Path, *, quality=None):
    body = external_request(archive, job_id="3dgs_202_images_contract")
    body["dataset_id"] = 202
    body["source_format"] = "image_zip"
    if quality is not None:
        body["algorithm"]["quality"] = quality
    body["input"]["files"][0].update(
        role="source_images_archive",
        relative_path="source/photos.zip",
        object_key="customers/10/raw/photos.zip",
        content_type="application/zip",
    )
    return body


def accept(client, body):
    response = client.post("/v1/3dgs/jobs", headers={"Authorization": f"Bearer {TOKEN}"}, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["accepted"], response.text
    return response.json()["external_job_id"]


def download_client(monkeypatch, body, payload):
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
            yield httpx.Response(200, content=payload, request=httpx.Request(method, url))

    monkeypatch.setattr("gsplat_service.external_protocol.httpx.Client", CloudClient)
    monkeypatch.setattr("gsplat_service.source_download.time.sleep", lambda seconds: None)


@pytest.mark.parametrize(
    "quality,iterations", [(None, 15000), ("fast", 8000), ("balanced", 15000), ("high", 30000)]
)
def test_image_job_auth_idempotency_quality_queue_and_monitor(
    tmp_path, image_archive, quality, iterations
):
    client, settings, _ = make_service(tmp_path)
    queue = ExperimentQueue(settings.data_root / "ooosplat-full/queue")
    client.app.state.enqueue_job = queue.enqueue
    body = image_request(image_archive, quality=quality)
    with client:
        assert client.post("/v1/3dgs/jobs", json=body).status_code == 401
        job_id = accept(client, body)
        assert accept(client, body) == job_id
        assert len(queue.pending()) == 1
        with client.app.state.session_factory() as session:
            job = session.get(Job, job_id)
            upload = session.get(Upload, job.upload_id)
            assert OOOSplatPreset.for_job(job.preset).iterations == iterations
            assert upload.extension == ".zip"
            assert upload.content_type == IMAGE_DATASET_TYPE
            assert upload.storage_path is None
        token = client.post(
            "/api/v1/auth/token",
            json={
                "username": "admin",
                "password": "test-password",
            },
        ).json()["access_token"]
        monitor = client.get("/api/v1/admin/jobs", headers={"Authorization": f"Bearer {token}"})
        record = next(item for item in monitor.json() if item["id"] == job_id)
        assert record["source"] == "platform" and record["input_kind"] == "images"
        cancel = client.post(
            f"/v1/3dgs/jobs/{body['job_id']}/cancel",
            json={
                "job_id": body["job_id"],
                "dataset_id": 202,
                "reason": "Integration test complete",
            },
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert cancel.status_code == 200 and cancel.json()["status"] == "cancelled"


@pytest.mark.parametrize(
    "changes",
    [
        {"role": "source_video"},
        {"content_type": "video/mp4"},
        {"relative_path": "photos.rar"},
        {"method": "PUT"},
        {"required": False},
        {"url": "file:///tmp/private.zip"},
    ],
)
def test_image_descriptor_errors_do_not_queue(tmp_path, image_archive, changes):
    client, _, queued = make_service(tmp_path)
    body = image_request(image_archive)
    body["input"]["files"][0].update(changes)
    with client:
        response = client.post(
            "/v1/3dgs/jobs", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert response.status_code == 200
        assert not response.json()["accepted"]
        assert response.json()["error"]["code"] == "INVALID_INPUT"
        assert not queued


@pytest.mark.parametrize("case", ["too_large", "multiple_files", "invalid_md5", "unknown_format"])
def test_invalid_image_envelope_does_not_queue(tmp_path, image_archive, case):
    client, settings, queued = make_service(tmp_path)
    body = image_request(image_archive)
    expected_http = 200
    if case == "too_large":
        settings.max_upload_bytes = 1
    elif case == "multiple_files":
        body["input"]["files"].append(copy.deepcopy(body["input"]["files"][0]))
    elif case == "invalid_md5":
        body["input"]["files"][0]["content_md5"] = "not-md5"
        expected_http = 422
    else:
        body["source_format"] = "images"
        expected_http = 422
    with client:
        response = client.post(
            "/v1/3dgs/jobs", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert response.status_code == expected_http
        if expected_http == 200:
            assert not response.json()["accepted"]
        assert not queued


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_download_extract_preserves_pixels_and_never_probes_video(
    tmp_path, image_archive, monkeypatch, scheme
):
    client, settings, _ = make_service(tmp_path)
    body = image_request(image_archive)
    body["input"]["files"][0]["url"] = scheme + "://storage.test/photos.zip?signature=exact"
    download_client(monkeypatch, body, image_archive.read_bytes())

    def unexpected_probe(*args):
        pytest.fail("image datasets must not be treated as videos")

    monkeypatch.setattr("gsplat_service.external_protocol.probe_video", unexpected_probe)
    with client:
        job_id = accept(client, body)
        source_dir = settings.jobs_dir / job_id / "source"
        io_handler = ExternalJobIO(settings, client.app.state.session_factory)
        source = io_handler.download_source(job_id, source_dir)
        assert source == source_dir / "input.images"
        assert not (source_dir / "input.mp4").exists()
        with zipfile.ZipFile(image_archive) as bundle:
            for name in ("000001.png", "000002.png"):
                assert (source / name).read_bytes() == bundle.read("scene/images/" + name)
        with Image.open(source / "000001.png") as photo:
            assert photo.mode == "RGBA" and photo.getpixel((0, 0)) == (20, 40, 60, 128)
        with client.app.state.session_factory() as session:
            job = session.get(Job, job_id)
            assert json.loads(job.upload.probe_json)["image_count"] == MIN_NEW_RECONSTRUCTION_PHOTOS
            assert (
                job.upload.actual_sha256 == hashlib.sha256(image_archive.read_bytes()).hexdigest()
            )
            assert session.get(ExternalJob, body["job_id"]).status == "processing"
        assert io_handler.download_source(job_id, source_dir) == source  # Recovery is idempotent.


@pytest.mark.parametrize(
    "case", ["md5", "short", "oversized", "bad_zip", "traversal", "symlink", "inflate"]
)
def test_reject_bad_download_or_archive_before_training(tmp_path, image_archive, monkeypatch, case):
    client, settings, _ = make_service(tmp_path)
    body = image_request(image_archive)
    payload = image_archive.read_bytes()
    expected_code = "INPUT_DOWNLOAD_FAILED"
    if case == "md5":
        body["input"]["files"][0]["content_md5"] = "0" * 32
    elif case == "short":
        payload = payload[:-1]
    elif case == "oversized":
        payload += b"oversized body"
    else:
        expected_code = "INPUT_ARCHIVE_INVALID"
        if case == "inflate":
            # Compressed ZIP is below the limit but decompressed photos exceed it.
            stream = io.BytesIO()
            photo = io.BytesIO()
            Image.new("RGB", (512, 512), "green").save(photo, "PNG")
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                for index in range(MIN_NEW_RECONSTRUCTION_PHOTOS):
                    bundle.writestr(f"{index:02d}.png", photo.getvalue())
            payload = stream.getvalue()
            settings.max_upload_bytes = len(payload) + 1
        elif case == "bad_zip":
            payload = b"not a ZIP"
        else:
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as bundle:
                if case == "traversal":
                    bundle.writestr("../escape.png", b"unsafe")
                else:
                    link = zipfile.ZipInfo("link.png")
                    link.external_attr = (stat.S_IFLNK | 0o777) << 16
                    bundle.writestr(link, "01.png")
            payload = stream.getvalue()
        body["input"]["files"][0].update(
            file_size=len(payload), content_md5=hashlib.md5(payload).hexdigest()
        )
    download_client(monkeypatch, body, payload)
    with client:
        job_id = accept(client, body)
        source_dir = settings.jobs_dir / job_id / "source"
        with pytest.raises(ExternalProtocolError) as error:
            ExternalJobIO(settings, client.app.state.session_factory).download_source(
                job_id, source_dir
            )
        assert error.value.code == expected_code
        assert not (source_dir / "input.zip").exists()
        assert not (source_dir / "input.images").exists()
        assert not (source_dir.parent / "escape.png").exists()


def test_actual_worker_handoff_upload_callback_and_workspace_purge(
    tmp_path, image_archive, monkeypatch
):
    client, settings, _ = make_service(tmp_path)
    body = image_request(image_archive)
    download_client(monkeypatch, body, image_archive.read_bytes())
    settings.worldmirror_pipeline_script = tmp_path / "existing-pipeline.sh"
    settings.worldmirror_pipeline_script.touch()
    runner = PipelineRunner(
        settings,
        client.app.state.session_factory,
        preset_override=OOOSplatPreset.for_job("reconstruction"),
    )
    called = []

    def pipeline(job_id, command, environment, log_path, iterations):
        source, root = Path(command[2]), Path(command[3])
        assert source == root / "source/input.images" and source.is_dir()
        assert len(list(source.glob("*.png"))) == MIN_NEW_RECONSTRUCTION_PHOTOS
        assert environment["OOOSPLAT_QUALITY"] == "balanced" and iterations == 15000
        called.append(job_id)
        (root / "results").mkdir()
        (root / "results/model.ply").write_bytes(b"ply-model")
        (root / "results/trajectory_color.mp4").write_bytes(b"mp4-preview")
        (root / "summary.json").write_text(
            json.dumps(
                {
                    "algorithm": "ooosplat-original-brush",
                    "input_images": MIN_NEW_RECONSTRUCTION_PHOTOS,
                    "gaussians": 1000,
                }
            )
        )

    monkeypatch.setattr(runner, "_run_pipeline_process", pipeline)
    monkeypatch.setattr(
        runner, "_run_sog_conversion", lambda job_id, model, sog: sog.write_bytes(b"sog-model")
    )
    published = []
    from gsplat_service.external_protocol import OUTPUT_SPECS

    # HTTP is stubbed, not publish(): exercise the genuine output declaration,
    # three streaming PUTs, success callback and credential scrubbing.
    base_client = httpx.Client
    uploaded = {}

    def request(self, method, url, headers, json=None, content=None):
        req = httpx.Request(method, url)
        if url == body["upload"]["url"]:
            assert len(json["outputs"]) == 3
            return httpx.Response(
                200,
                json={
                    "accepted": True,
                    "job_id": body["job_id"],
                    "files": [
                        dict(
                            item,
                            object_key="derived/" + item["relative_path"],
                            url="http://storage.test/" + item["role"],
                            method="PUT",
                            headers={},
                        )
                        for item in json["outputs"]
                    ],
                },
                request=req,
            )
        if method == "PUT":
            uploaded[url.rsplit("/", 1)[-1]] = b"".join(content)
            return httpx.Response(200, request=req)
        assert url == body["callback"]["url"]
        published.append(json)
        return httpx.Response(200, json={"accepted": True}, request=req)

    monkeypatch.setattr(base_client, "request", request, raising=False)
    with client:
        job_id = accept(client, body)
        assert runner.run(job_id)["status"] == "completed"
        assert called == [job_id] and set(uploaded) == set(OUTPUT_SPECS)
        assert uploaded["preview_video"] == b"mp4-preview"
        assert published[0]["status"] == "success"
        assert published[0]["dataset_id"] == 202
        assert {o["relative_path"] for o in published[0]["outputs"]} == {
            "3dgs/model.ply",
            "3dgs/model.sog",
            "3dgs/model.mp4",
        }
        assert not (settings.jobs_dir / job_id).exists()
        with client.app.state.session_factory() as session:
            external = session.get(ExternalJob, body["job_id"])
            assert external.callback_status == "success" and external.request_json is None


def test_invalid_archive_failure_callback_is_not_retryable(tmp_path, image_archive, monkeypatch):
    client, settings, _ = make_service(tmp_path)
    body = image_request(image_archive)
    callbacks = []
    monkeypatch.setattr(
        ExternalJobIO, "_send_callback", lambda self, request, payload: callbacks.append(payload)
    )
    with client:
        job_id = accept(client, body)
        ExternalJobIO(settings, client.app.state.session_factory).callback_failure(
            job_id,
            ExternalProtocolError("invalid ZIP", "INPUT_ARCHIVE_INVALID"),
        )
        assert callbacks[0]["error"] == {
            "code": "INPUT_ARCHIVE_INVALID",
            "display_code": "403",
            "message": "This image set could not be read. Check the ZIP and the images inside it, then upload it again.",
            "retryable": False,
        }


def test_cloud_archive_below_minimum_fails_before_reconstruction(tmp_path, monkeypatch):
    count = MIN_NEW_RECONSTRUCTION_PHOTOS - 1
    archive = make_image_archive(tmp_path / "too-few.zip", count)
    client, settings, _ = make_service(tmp_path)
    body = image_request(archive)
    download_client(monkeypatch, body, archive.read_bytes())
    settings.worldmirror_pipeline_script = tmp_path / "existing-pipeline.sh"
    settings.worldmirror_pipeline_script.touch()
    runner = PipelineRunner(
        settings,
        client.app.state.session_factory,
        preset_override=OOOSplatPreset.for_job("reconstruction"),
    )
    monkeypatch.setattr(
        runner, "_run_pipeline_process", lambda *args: pytest.fail("underfilled input ran SfM")
    )
    callbacks = []
    monkeypatch.setattr(
        ExternalJobIO, "_send_callback", lambda self, request, payload: callbacks.append(payload)
    )
    with client:
        job_id = accept(client, body)
        source_dir = settings.jobs_dir / job_id / "source"
        with pytest.raises(ExternalProtocolError, match=f"contains {count} photos") as exc:
            runner.run(job_id)
        assert exc.value.code == "INPUT_TOO_FEW_PHOTOS"
        assert not (source_dir / "input.images").exists()
        assert not (source_dir / "input.zip").exists()
        response = client.get(
            f"/v1/3dgs/jobs/{body['job_id']}", headers={"Authorization": f"Bearer {TOKEN}"}
        ).json()
        assert response["status"] == "failed"
        assert response["error_display_code"] == "406"
    assert callbacks[0]["error"] == {
        "code": "INPUT_TOO_FEW_PHOTOS",
        "display_code": "406",
        "message": "This image set has too few photos. Add more photos of the same scene and upload it again.",
        "retryable": False,
    }


def test_platform_payload_string_file_size_relative_zip_path_and_private_http(
    tmp_path, image_archive,
):
    """Match the platform payload's shape without storing its actual IDs/URLs."""
    body = image_request(image_archive, quality="balanced")
    descriptor = body["input"]["files"][0]
    descriptor.update(
        relative_path="3dgs-image.zip", file_size="136374321",
        content_md5="0123456789abcdef0123456789abcdef",
        url="http://192.168.0.122:9000/example/photos.zip?signature=TEST_ONLY",
        headers={},
    )
    body["upload"]["url"] = "http://192.168.0.122:3000/example/upload-urls?signature=TEST_ONLY"
    body["callback"]["url"] = "http://192.168.0.122:3000/example/callback?signature=TEST_ONLY"
    parsed = ExternalJobRequest.model_validate(body)
    assert parsed.input.files[0].file_size == 136374321
    client, _, queued = make_service(tmp_path)
    with client:
        job_id = accept(client, body)
        assert queued == [job_id]
        with client.app.state.session_factory() as session:
            job = session.get(Job, job_id)
            assert job.upload.size_bytes == 136374321
            assert job.upload.extension == ".zip"
            assert job.upload.filename == "3dgs-image.zip"
            assert job.preset == "reconstruction"
