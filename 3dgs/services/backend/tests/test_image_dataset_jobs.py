import subprocess
from pathlib import Path

import pytest
from PIL import Image

from gsplat_service.auth import issue_access_token
from gsplat_service.image_datasets import prepare_job_source, snapshot_images
from gsplat_service.pipeline import PipelineRunner


def photos(root: Path, extension: str = "png") -> Path:
    source = root / "scene"
    source.mkdir(parents=True)
    for i in range(3):
        Image.new("RGB", (64, 48), (i * 50, 120, 40)).save(source / f"frame_{i}.{extension}")
    return source


def test_import_is_disabled_by_default_and_requires_admin(service, auth_headers, tmp_path):
    client, settings, _ = service
    body = {"relative_path": "scene", "name": "Test Scene"}
    assert client.post("/api/v1/admin/image-datasets", json=body).status_code == 401
    assert (
        client.post("/api/v1/admin/image-datasets", json=body, headers=auth_headers).status_code
        == 403
    )
    settings.image_dataset_import_root = tmp_path / "datasets"
    token, _ = issue_access_token(settings, "other-user")
    assert (
        client.post(
            "/api/v1/admin/image-datasets", json=body, headers={"Authorization": "Bearer " + token}
        ).status_code
        == 403
    )


@pytest.mark.parametrize("extension", ["png", "jpg", "webp"])
def test_image_import_queue_worker_artifacts_thumbnail_and_delete(
    service,
    auth_headers,
    tmp_path,
    monkeypatch,
    extension,
):
    client, settings, queued = service
    settings.image_dataset_import_root = tmp_path / "datasets"
    source = photos(settings.image_dataset_import_root, extension)
    response = client.post(
        "/api/v1/admin/image-datasets",
        headers=auth_headers,
        json={"relative_path": "scene", "name": "DrJohnson"},
    )
    assert response.status_code == 201, response.text
    upload = response.json()
    assert upload["probe"]["image_count"] == 3
    snapshot = settings.upload_dir / upload["id"]
    assert snapshot.is_dir()
    assert (
        client.post(
            "/api/v1/jobs",
            headers=auth_headers,
            json={"upload_id": upload["id"], "orientation": "180"},
        ).status_code
        == 422
    )
    response = client.post("/api/v1/jobs", headers=auth_headers, json={"upload_id": upload["id"]})
    assert response.status_code == 202, response.text
    job = response.json()
    assert queued == [job["id"]]
    assert job["input_name"] == "DrJohnson" and job["input_kind"] == "images"
    assert client.get("/api/v1/jobs", headers=auth_headers).json()[0]["id"] == job["id"]
    settings.worldmirror_pipeline_script = tmp_path / "fake-pipeline.sh"
    settings.worldmirror_pipeline_script.touch()
    runner = PipelineRunner(settings, client.app.state.session_factory)

    def fake_pipeline(job_id, command, environment, log_path, iterations):
        input_path, project = Path(command[2]), Path(command[3])
        assert input_path.is_dir() and len(list(input_path.iterdir())) == 3
        assert input_path == project / "source/input.images"
        assert environment["JOB_ID"] == job_id and iterations == 10000
        results = project / "results"
        results.mkdir()
        for name in ["model.ply", "checkpoint.pt", "trajectory_color.mp4"]:
            (results / name).write_bytes(b"test artifact")
        (project / "summary.json").write_text("{}")

    monkeypatch.setattr(runner, "_run_pipeline_process", fake_pipeline)
    monkeypatch.setattr(
        runner, "_run_sog_conversion", lambda job_id, model, sog: sog.write_bytes(b"sog")
    )
    assert runner.run(job["id"])["status"] == "completed"
    complete = client.get("/api/v1/jobs/" + job["id"], headers=auth_headers).json()
    assert {"source_ply", "mobile_sog", "preview_video"} <= {
        a["kind"] for a in complete["artifacts"]
    }
    # A retained upload archive must never be mistaken for the thumbnail input.
    (settings.jobs_dir / job["id"] / "source" / "input.zip").write_bytes(b"archive-not-a-photo")
    original_run = subprocess.run

    def still_image_run(command, **kwargs):
        assert "-ss" not in command
        assert command[command.index("-i") + 1].endswith("." + extension)
        return original_run(command, **kwargs)

    monkeypatch.setattr("gsplat_service.api.subprocess.run", still_image_run)
    thumbnail = client.post("/api/v1/jobs/" + job["id"] + "/thumbnail/access", headers=auth_headers)
    assert thumbnail.status_code == 200, thumbnail.text
    assert client.get(thumbnail.json()["url"]).status_code == 200
    deleted = client.delete("/api/v1/jobs/" + job["id"], headers=auth_headers)
    assert deleted.status_code == 200, deleted.text
    assert not snapshot.exists()
    assert len(list(source.iterdir())) == 3  # Original dataset never belongs to the deletion scope.


def test_rejects_path_escape_symlink_corrupt_and_over_budget(tmp_path):
    root = tmp_path / "datasets"
    source = photos(root)
    destination = tmp_path / "snapshot"
    for relative in ("../scene", str(source), "."):
        with pytest.raises(ValueError):
            snapshot_images(root, relative, destination, 10**8)
    with pytest.raises(ValueError, match="size limit"):
        snapshot_images(root, "scene", destination, 1)
    (source / "link.png").symlink_to(source / "frame_0.png")
    with pytest.raises(ValueError, match="symlinks"):
        snapshot_images(root, "scene", destination, 10**8)
    (source / "link.png").unlink()
    (source / "bad.png").write_bytes(b"not an image")
    with pytest.raises(OSError):
        snapshot_images(root, "scene", destination, 10**8)
    assert not destination.exists()
    with pytest.raises(ValueError, match="outside managed uploads"):
        prepare_job_source(
            source, tmp_path / "uploads", tmp_path / "job", image_dataset=True, extension=".images"
        )


def test_cancel_and_retry_image_jobs_are_normal_jobs(service, auth_headers, tmp_path):
    client, settings, queued = service
    settings.image_dataset_import_root = tmp_path / "datasets"
    photos(settings.image_dataset_import_root)
    upload = client.post(
        "/api/v1/admin/image-datasets",
        headers=auth_headers,
        json={"relative_path": "scene", "name": "retry-images"},
    ).json()
    job = client.post("/api/v1/jobs", headers=auth_headers, json={"upload_id": upload["id"]}).json()
    assert (
        client.post("/api/v1/jobs/" + job["id"] + "/cancel", headers=auth_headers).json()["status"]
        == "cancelled"
    )
    retry = client.post("/api/v1/jobs/" + job["id"] + "/retry", headers=auth_headers)
    assert retry.status_code == 202
    assert retry.json()["input_kind"] == "images"
    assert queued == [job["id"], retry.json()["id"]]
