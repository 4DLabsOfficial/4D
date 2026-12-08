"""Cloud gateway contracts/security; fake native fixtures are not GPU quality tests."""

import io
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Annotated

import pytest
from fastapi import Header, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from test_recapture_api import FAKE_NATIVE, no_gpu

from gsplat_service.recapture_cloud import PREFIX, Owner, PlatformAuth, create_cloud_app
from gsplat_service.recapture_runtime import RecaptureManager, RecaptureSettings, read, save


@pytest.fixture
def cloud(tmp_path):
    base = tmp_path / "sources" / "original"
    base.mkdir(parents=True)
    save(base / "project.json", {})
    save(base / "state.json", {})
    (base / "original.bin").write_bytes(b"ORIGINAL")
    registry, acl = tmp_path / "sources.json", tmp_path / "acl.json"
    save(registry, {"room": {"path": str(base), "name": "Room"}})
    save(acl, {"room": {"customer_id": 1, "username": "owner"}})
    driver = tmp_path / "fake-native"
    driver.write_text(FAKE_NATIVE.replace("#!PYTHON", "#!" + sys.executable))
    driver.chmod(0o700)
    engines = tmp_path / "engines"
    for name in ("ffmpeg", "ffprobe", "linux/colmap/bin/colmap", "linux/brush/brush_app"):
        path = engines / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    settings = RecaptureSettings(
        root=tmp_path / "api",
        source_root=base.parent,
        sources_manifest=registry,
        driver=driver,
        engine_dir=engines,
        token="fixture-token-not-deployed-secret",
        native_timeout_seconds=4,
    )

    def auth(authorization: Annotated[str | None, Header()] = None):
        if authorization == "Bearer owner":
            return Owner(1, 7, "owner")
        if authorization == "Bearer intruder":
            return Owner(2, 8, "intruder")
        raise HTTPException(401, "login required")

    app = create_cloud_app(
        settings,
        acl=acl,
        selector=tmp_path / "selector.py",
        main_scripts=tmp_path,
        python=Path(sys.executable),
        auth=auth,
        manager_factory=lambda s: RecaptureManager(s, lease_factory=no_gpu),
    )
    with TestClient(app) as client:
        yield client, app.state.cloud, settings


HEADERS = {"Authorization": "Bearer owner"}
OTHER = {"Authorization": "Bearer intruder"}


def archive():
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        for i in range(2):
            png = io.BytesIO()
            Image.new("RGB", (32, 24), (100 + i, 50, 20)).save(png, format="PNG")
            z.writestr(f"frame_{i:04d}.png", png.getvalue())
    return output.getvalue()


def upload(client, content=None):
    content = archive() if content is None else content
    response = client.post(
        PREFIX + "/uploads", headers=HEADERS, json={"filename": "new.zip", "bytes": len(content)}
    )
    assert response.status_code == 201, response.text
    identity = response.json()["upload_id"]
    response = client.put(f"{PREFIX}/uploads/{identity}/chunks/0", headers=HEADERS, content=content)
    assert response.status_code == 200, response.text
    return identity


def submit(client, identity, job="cloud-test"):
    completed = client.post(f"{PREFIX}/uploads/{identity}/complete", headers=HEADERS)
    assert completed.status_code == 200, completed.text
    body = {"job_id": job, "source_id": "room", "upload_id": identity}
    response = client.post(PREFIX + "/jobs", headers=HEADERS, json=body)
    assert response.status_code == 202, response.text
    return body


def terminal(client, job="cloud-test", native_started=False):
    for _ in range(200):
        state = client.get(f"{PREFIX}/jobs/{job}", headers=HEADERS).json()
        if state["status"] in ("completed", "failed", "cancelled"):
            return state
        if native_started and state["stage"] == "training":
            return state
        time.sleep(0.02)
    raise AssertionError(state)


def test_requires_platform_auth(cloud):
    client, _, _ = cloud
    assert client.get(PREFIX + "/sources").status_code == 401
    assert client.get(PREFIX + "/jobs").status_code == 401


def test_source_acl(cloud):
    client, _, _ = cloud
    assert len(client.get(PREFIX + "/sources", headers=HEADERS).json()["sources"]) == 1
    assert client.get(PREFIX + "/sources", headers=OTHER).json()["sources"] == []


def test_source_dataset_binding_is_explicit_scoped_and_has_no_private_paths(cloud):
    client, _, settings = cloud
    registry = read(settings.sources_manifest)
    registry["room"].update(dataset_id=300, external_job_id="three_dgs_300_revision", token="private")
    save(settings.sources_manifest, registry)
    rows = client.get(PREFIX + "/sources", headers=HEADERS).json()["sources"]
    assert rows == [{"source_id": "room", "name": "Room", "dataset_id": 300,
                     "external_job_id": "three_dgs_300_revision"}]
    assert client.get(PREFIX + "/sources", headers=OTHER).json()["sources"] == []


@pytest.mark.parametrize("invalid", [True, -1, "300", None])
def test_source_invalid_dataset_association_not_published(cloud, invalid):
    client, _, settings = cloud
    registry = read(settings.sources_manifest)
    registry["room"]["dataset_id"] = invalid
    save(settings.sources_manifest, registry)
    assert client.get(PREFIX + "/sources", headers=HEADERS).json()["sources"] == [{"source_id": "room", "name": "Room"}]


@pytest.mark.parametrize("name", ["../bad.mp4", "bad\\new.mp4", "bad.exe", "bad\n.mp4"])
def test_upload_names_rejected(cloud, name):
    client, _, _ = cloud
    assert (
        client.post(
            PREFIX + "/uploads", headers=HEADERS, json={"filename": name, "bytes": 10}
        ).status_code
        == 422
    )


def test_chunk_retry_and_resume(cloud):
    client, _, _ = cloud
    identity = upload(client)
    url = f"{PREFIX}/uploads/{identity}"
    assert client.put(url + "/chunks/0", headers=HEADERS, content=archive()).status_code == 200
    assert client.put(url + "/chunks/0", headers=HEADERS, content=b"changed").status_code == 409
    assert client.get(url, headers=OTHER).status_code == 404
    assert client.put(url + "/chunks/0", headers=OTHER, content=b"x").status_code == 404


def test_incomplete_upload_not_accepted(cloud):
    client, _, _ = cloud
    identity = client.post(
        PREFIX + "/uploads", headers=HEADERS, json={"filename": "new.mp4", "bytes": 10}
    ).json()["upload_id"]
    assert client.post(f"{PREFIX}/uploads/{identity}/complete", headers=HEADERS).status_code == 409
    assert (
        client.put(
            f"{PREFIX}/uploads/{identity}/chunks/1", headers=HEADERS, content=b"x"
        ).status_code
        == 409
    )


def test_owner_job_lifecycle_and_ticket(cloud):
    client, service, _ = cloud
    identity = upload(client)
    body = submit(client, identity)
    state = terminal(client)
    assert state["status"] == "completed", state
    assert state["source_unchanged"] is True
    assert state["registered_new_images"] == 2
    assert state["processing_seconds"] >= state["preparation_seconds"]
    assert client.post(PREFIX + "/jobs", headers=HEADERS, json=body).status_code == 202
    assert len(service.native.futures) == 1
    assert client.get(PREFIX + "/jobs/cloud-test", headers=OTHER).status_code == 404
    assert client.get(PREFIX + "/jobs", headers=OTHER).json()["jobs"] == []
    assert client.post(PREFIX + "/jobs/cloud-test/model-ticket", headers=OTHER).status_code == 404
    ticket = client.post(PREFIX + "/jobs/cloud-test/model-ticket", headers=HEADERS).json()
    response = client.get(ticket["path"], headers={"Range": "bytes=0-2"})
    assert response.status_code == 206 and response.content == b"ply"
    assert client.get(ticket["path"].replace("signature=", "signature=x")).status_code == 403
    assert len(client.get(PREFIX + "/sources", headers=HEADERS).json()["sources"]) == 2
    assert client.get(PREFIX + "/sources", headers=OTHER).json()["sources"] == []
    assert "artifact_path" not in state and "owner" not in state


def test_no_cross_owner_job_creation(cloud):
    client, _, _ = cloud
    identity = upload(client)
    client.post(f"{PREFIX}/uploads/{identity}/complete", headers=HEADERS)
    assert (
        client.post(
            PREFIX + "/jobs",
            headers=OTHER,
            json={"job_id": "intruder", "source_id": "room", "upload_id": identity},
        ).status_code
        == 404
    )


def test_reject_bad_zip_without_admitting_job(cloud):
    client, _, _ = cloud
    identity = upload(client, b"not a zip")
    assert client.post(f"{PREFIX}/uploads/{identity}/complete", headers=HEADERS).status_code == 422
    assert client.get(PREFIX + "/jobs", headers=HEADERS).json()["jobs"] == []


def test_preparation_failure_retains_diagnostics_and_source(cloud):
    client, service, settings = cloud
    identity = client.post(
        PREFIX + "/uploads", headers=HEADERS, json={"filename": "source.mp4", "bytes": 3}
    ).json()["upload_id"]
    client.put(f"{PREFIX}/uploads/{identity}/chunks/0", headers=HEADERS, content=b"bad")
    submit(client, identity)
    assert terminal(client)["status"] == "failed"
    assert (service.root / "jobs/cloud-test/prepare-error.log").exists()
    assert read(settings.sources_manifest)["room"]["name"] == "Room"


def test_queued_preparation_is_not_processing_time(cloud):
    _, service, _ = cloud
    state = dict(
        job_id="queued",
        source_id="room",
        filename="x.mp4",
        status="queued",
        stage="queued",
        progress=0,
        created_at=time.time() - 900,
        started_at=None,
        preparation_seconds=0,
        queue_wait_seconds=0,
        native_started=False,
    )
    assert service.public(state)["processing_seconds"] == 0


def test_platform_origin_cannot_be_replaced():
    with pytest.raises(ValueError):
        PlatformAuth("http://attacker.invalid/api")


def test_queued_cancel_does_not_wait_for_previous_job(cloud):
    client, service, _ = cloud
    release = threading.Event()
    blocked = service.pool.submit(release.wait, 10)
    try:
        identity = upload(client)
        submit(client, identity)
        result = client.post(PREFIX + "/jobs/cloud-test/cancel", headers=HEADERS)
        assert result.status_code == 200
        assert result.json()["status"] == "cancelled"
        assert result.json()["processing_seconds"] == 0
        assert not service.native.futures
    finally:
        release.set()
        blocked.result()


def test_cancel_video_preparation_drains_child(cloud, tmp_path):
    client, service, _ = cloud
    service.selector = tmp_path / "blocking-selector.py"
    service.selector.write_text("import time\ntime.sleep(60)\n")
    identity = client.post(
        PREFIX + "/uploads", headers=HEADERS, json={"filename": "source.mp4", "bytes": 3}
    ).json()["upload_id"]
    client.put(f"{PREFIX}/uploads/{identity}/chunks/0", headers=HEADERS, content=b"bad")
    submit(client, identity)
    for _ in range(100):
        if "cloud-test" in service.processes:
            break
        time.sleep(0.01)
    child = service.processes["cloud-test"]
    response = client.post(PREFIX + "/jobs/cloud-test/cancel", headers=HEADERS)
    assert response.status_code == 200
    assert terminal(client)["status"] == "cancelled"
    assert child.poll() is not None
    assert not service.native.futures


def test_original_model_ticket_is_read_only_and_scoped(cloud):
    client, _, settings = cloud
    base = Path(read(settings.sources_manifest)["room"]["path"])
    (base / "final.ply").write_bytes(b"ply\noriginal fixture\n")
    response = client.post(PREFIX + "/sources/room/model-ticket", headers=HEADERS)
    assert response.status_code == 200
    ticket = response.json()["path"]
    assert client.get(ticket, headers={"Range": "bytes=0-2"}).content == b"ply"
    assert client.post(PREFIX + "/sources/room/model-ticket", headers=OTHER).status_code == 404
    assert (
        client.get(ticket.replace("source-models/room", "source-models/other")).status_code == 403
    )
    assert client.get(ticket.replace("/source-models/", "/models/")).status_code == 403
    assert (base / "final.ply").read_bytes() == b"ply\noriginal fixture\n"
