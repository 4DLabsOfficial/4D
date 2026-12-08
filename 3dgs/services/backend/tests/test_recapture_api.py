"""HTTP/state/security tests using an explicit fake native protocol fixture.

These tests do NOT claim COLMAP/Brush reconstruction or visual quality. Real
native/GPU integration is run separately against a disjoint image partition.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from gsplat_service.recapture_api import PREFIX, create_recapture_app
from gsplat_service.recapture_runtime import RecaptureManager, RecaptureSettings

FAKE_NATIVE = r"""#!PYTHON
import hashlib,json,os,sys,time
from pathlib import Path
r=json.loads(Path(sys.argv[1]).read_text())
def emit(x):print(json.dumps(x),flush=True)
def identity(p):
 p=Path(p)
 data=p.read_bytes() if p.is_file() else b''.join(f.read_bytes() for f in sorted(p.glob('*.png')))
 return hashlib.sha256(data).hexdigest()
mode=os.environ.get('RECAPTURE_TEST_MODE','normal')
if r['action']=='inspect':
 emit({'kind':'inspection','source':{'eligible':True,'warmAvailable':True,'sourceIdentity':'old-source'},
       'input':{'compatible':True,'sourceIdentity':identity(r['new_input'])}})
 sys.exit(0)
if mode=='block':time.sleep(60)
if mode=='native-crash':
 emit({'kind':'event','event':{'kind':'log','message':'corrupted size vs. prev_size',
       'stage':'matching','progress':32}})
 time.sleep(60)
if mode=='error':emit({'kind':'error','error':'explicit native failure'});sys.exit(4)
if identity(r['new_input'])!=r['input_identity']:
 emit({'kind':'error','error':'input identity changed'});sys.exit(1)
if mode=='mutate':(Path(r['base_project'])/'original.bin').write_bytes(b'CHANGED')
p=Path(r['output'])/'derived';p.mkdir()
f=p/'final.ply'
f.write_bytes(b'ply\nformat ascii 1.0\nelement vertex 1\n'
 b'property float x\nend_header\n0\n')
new=0 if mode=='zero-new' else 2
plan={'reconstruction':'full' if r['condition']=='geometry' else 'incremental',
      'training':'warm' if r['condition']=='good' else 'cold'}
recipe={'version':2,'normalParametersVersion':1,'initial':plan,'actual':plan,
        'options':{'allowFallback':r['allow_fallback']},
        'reconstructionFallbacks':0,'trainingFallbacks':0}
if mode=='unapproved-fallback':recipe['options']['allowFallback']=True
if mode=='short-recipe':recipe['normalParametersVersion']=None
state={'reshoot':{'registeredReshootCount':new,'recipe':recipe}}
(p/'state.json').write_text(json.dumps(state))
(p/'project.json').write_text('{}')
event={'stage':'training','progress':75,'stageProgress':50,'message':'protocol fixture'}
emit({'kind':'event','event':event})
result={'projectPath':str(p),'finalPly':str(f),'fileSize':f.stat().st_size,
 'splatCount':1,'registeredImages':4}
emit({'kind':'result','result':result})
"""


@contextlib.contextmanager
def no_gpu(_job_id):
    yield 0


@pytest.fixture
def recapture(tmp_path):
    sources = tmp_path / "sources"
    base = sources / "base"
    base.mkdir(parents=True)
    (base / "project.json").write_text('{"id":"test"}')
    (base / "state.json").write_text("{}")
    (base / "original.bin").write_bytes(b"ORIGINAL")
    registry = tmp_path / "sources.json"
    registry.write_text(json.dumps({"old-room": {"path": str(base), "name": "room"}}))
    driver = tmp_path / "native-test-fixture"
    driver.write_text(FAKE_NATIVE.replace("#!PYTHON", "#!" + sys.executable))
    driver.chmod(0o700)
    environment = {}
    for relative in ("ffmpeg", "ffprobe", "linux/colmap/bin/colmap", "linux/brush/brush_app"):
        entry = tmp_path / "engines" / relative
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text("native protocol fixture placeholder; not executed\n")
    settings = RecaptureSettings(
        root=tmp_path / "recapture",
        source_root=sources,
        sources_manifest=registry,
        driver=driver,
        engine_dir=tmp_path / "engines",
        token="test-token-only-not-a-real-credential",
        engine_environment=environment,
        native_timeout_seconds=2,
    )
    app = create_recapture_app(
        settings, manager_factory=lambda s: RecaptureManager(s, lease_factory=no_gpu)
    )
    with TestClient(app) as client:
        yield client, app.state.manager, settings, base, environment


def headers(settings):
    return {"Authorization": "Bearer " + settings.token}


def upload(client, settings, data=b"fixture video bytes", filename="new.mp4"):
    response = client.post(
        PREFIX + "/uploads", params={"filename": filename}, headers=headers(settings), content=data
    )
    assert response.status_code == 201, response.text
    return response.json()["upload_id"]


def preflight(client, settings, upload_id):
    response = client.post(
        PREFIX + "/preflight",
        headers=headers(settings),
        json={"source_id": "old-room", "upload_id": upload_id, "model_condition": "good"},
    )
    assert response.status_code == 200, response.text
    return response.json()["preflight_id"]


def submit(client, manager, settings, preflight_id, job_id="new-job"):
    response = client.post(
        PREFIX + "/jobs",
        headers=headers(settings),
        json={"job_id": job_id, "preflight_id": preflight_id},
    )
    assert response.status_code == 202, response.text
    manager.futures[job_id].result(timeout=10)
    return client.get(PREFIX + "/jobs/" + job_id, headers=headers(settings)).json()


def test_auth_required_and_does_not_expose_token(recapture):
    client, _, settings, _, _ = recapture
    assert client.get(PREFIX + "/sources").status_code == 401
    assert (
        client.get(PREFIX + "/sources", headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )


def test_server_video_manifest_is_pinned_through_preflight_and_admission(recapture):
    client, manager, settings, _, _ = recapture
    identity = upload(client, settings)
    directory = settings.root / "uploads" / identity
    path = directory / "selected-video.json"
    path.write_text('{"private":"server-prepared fixture"}')
    receipt = json.loads((directory / "upload.json").read_text())
    receipt["selected_video_manifest"] = str(path)
    (directory / "upload.json").write_text(json.dumps(receipt))
    prepared = preflight(client, settings, identity)
    native = json.loads(
        (settings.root / "preflights" / prepared / "inspect-request.json").read_text()
    )
    assert native["selected_video_manifest"] == str(path)
    path.write_text('{"private":"changed"}')
    response = client.post(
        PREFIX + "/jobs",
        headers=headers(settings),
        json={"job_id": "video-fixture", "preflight_id": prepared},
    )
    assert response.status_code == 409
    assert "provenance changed" in response.text


def test_verified_video_origin_is_forwarded_to_run_and_cannot_be_client_supplied(recapture):
    client, manager, settings, _, _ = recapture
    identity = upload(client, settings)
    directory = settings.root / "uploads" / identity
    path = directory / "selected-video.json"
    path.write_text('{"private":"server-prepared fixture"}')
    receipt = json.loads((directory / "upload.json").read_text())
    receipt["selected_video_manifest"] = str(path)
    (directory / "upload.json").write_text(json.dumps(receipt))
    result = submit(client, manager, settings, preflight(client, settings, identity))
    assert result["status"] == "completed"
    run = json.loads((settings.root / "jobs/new-job/native-request.json").read_text())
    assert run["selected_video_manifest"] == str(path)
    response = client.post(
        PREFIX + "/preflight",
        headers=headers(settings),
        json={
            "source_id": "old-room",
            "upload_id": identity,
            "model_condition": "good",
            "selected_video_manifest": str(path),
        },
    )
    assert response.status_code == 422


def test_video_marker_cannot_escape_private_upload_scope(recapture):
    client, _, settings, base, _ = recapture
    identity = upload(client, settings)
    directory = settings.root / "uploads" / identity
    receipt = json.loads((directory / "upload.json").read_text())
    receipt["selected_video_manifest"] = str(base / "project.json")
    (directory / "upload.json").write_text(json.dumps(receipt))
    response = client.post(
        PREFIX + "/preflight",
        headers=headers(settings),
        json={"source_id": "old-room", "upload_id": identity, "model_condition": "good"},
    )
    assert response.status_code == 409
    assert client.get(PREFIX + "/sources", headers=headers(settings)).json() == {
        "sources": [{"source_id": "old-room", "name": "room"}]
    }
    assert settings.token not in client.get("/health").text


def test_retrieval_cache_scope_cannot_follow_a_link_outside_private_storage(recapture):
    from dataclasses import replace

    _, _, settings, _, _ = recapture
    replace(settings, retrieval_cache=settings.root / "retrieval-cache").validate()
    outside = settings.root.parent.parent / "foreign-cache"
    with pytest.raises(ValueError, match="private runtime/source scope"):
        replace(settings, retrieval_cache=outside).validate()
    link = settings.root / "cache-escape"
    link.symlink_to(settings.root.parent.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="private runtime/source scope"):
        replace(settings, retrieval_cache=link / "foreign-cache").validate()


def test_full_http_protocol_and_original_immutability(recapture):
    client, manager, settings, base, _ = recapture
    original = (base / "original.bin").read_bytes()
    uid = upload(client, settings)
    pid = preflight(client, settings, uid)
    result = submit(client, manager, settings, pid)
    assert result["status"] == "completed" and result["source_unchanged"]
    assert result["registered_new_images"] == 2 and result["progress"] == 100
    assert result["processing_seconds"] > 0
    assert "artifact_path" not in result and "native_project" not in result
    assert (base / "original.bin").read_bytes() == original
    model = client.get(PREFIX + "/jobs/new-job/artifacts/model.ply", headers=headers(settings))
    assert model.status_code == 200 and model.content.startswith(b"ply\n")
    assert hashlib.sha256(model.content).hexdigest() == result["artifacts"][0]["sha256"]
    partial = client.get(
        PREFIX + "/jobs/new-job/artifacts/model.ply",
        headers=headers(settings) | {"Range": "bytes=0-15"},
    )
    assert partial.status_code == 206 and partial.content == model.content[:16]


def test_verified_derived_result_can_be_used_as_the_next_recapture_source(recapture):
    client, manager, settings, _, _ = recapture
    first = submit(client, manager, settings, preflight(client, settings, upload(client, settings)))
    source_id = first["derived_source_id"]
    assert manager.source_path(source_id).is_relative_to(settings.root / "jobs/new-job")
    assert source_id in {
        r["source_id"]
        for r in client.get(PREFIX + "/sources", headers=headers(settings)).json()["sources"]
    }
    uid = upload(client, settings, b"a genuinely different input fixture")
    response = client.post(
        PREFIX + "/preflight",
        headers=headers(settings),
        json={"source_id": source_id, "upload_id": uid, "model_condition": "good"},
    )
    assert response.status_code == 200
    second = submit(client, manager, settings, response.json()["preflight_id"], "second-job")
    assert second["status"] == "completed" and second["source_id"] == source_id


def test_repeated_submission_is_idempotent_and_preflight_cannot_be_reused(recapture):
    client, manager, settings, _, _ = recapture
    pid = preflight(client, settings, upload(client, settings))
    result = submit(client, manager, settings, pid)
    original_future = manager.futures["new-job"]
    response = client.post(
        PREFIX + "/jobs", headers=headers(settings), json={"job_id": "new-job", "preflight_id": pid}
    )
    assert response.status_code == 202 and response.json()["status"] == result["status"]
    assert manager.futures["new-job"] is original_future
    assert (
        client.post(
            PREFIX + "/jobs",
            headers=headers(settings),
            json={"job_id": "other-job", "preflight_id": pid},
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "mode", ["error", "zero-new", "mutate", "unapproved-fallback", "short-recipe"]
)
def test_native_failures_or_zero_new_images_never_publish_a_model(recapture, mode):
    client, manager, settings, _, environment = recapture
    environment["RECAPTURE_TEST_MODE"] = mode
    pid = preflight(client, settings, upload(client, settings))
    result = submit(client, manager, settings, pid)
    assert result["status"] == "failed" and not result["artifacts"]
    assert (
        client.get(
            PREFIX + "/jobs/new-job/artifacts/model.ply", headers=headers(settings)
        ).status_code
        == 409
    )


def test_old_source_change_after_preflight_is_rejected_before_execution(recapture):
    client, manager, settings, base, _ = recapture
    pid = preflight(client, settings, upload(client, settings))
    (base / "original.bin").write_bytes(b"DIFFERENT")
    result = submit(client, manager, settings, pid)
    assert result["status"] == "failed" and result["error_code"] == "SOURCE_CHANGED"
    assert result["error_display_code"] == "433" and "SOURCE_CHANGED" not in result["error"]
    assert "SOURCE_CHANGED" in manager.state("new-job")["error"]
    assert result["processing_seconds"] > 0  # The failed source hash check really used CPU time.
    assert not (settings.root / "jobs/new-job/native-request.json").exists()


def test_input_change_after_preflight_is_rejected_by_native_identity(recapture):
    client, manager, settings, _, _ = recapture
    uid = upload(client, settings)
    pid = preflight(client, settings, uid)
    manager.upload_path(uid).write_bytes(b"changed source bytes")
    assert submit(client, manager, settings, pid)["status"] == "failed"


def test_driver_change_invalidates_preflight_instead_of_silent_algorithm_swap(recapture):
    client, _, settings, _, _ = recapture
    pid = preflight(client, settings, upload(client, settings))
    settings.driver.write_text(settings.driver.read_text() + "\n# new driver version\n")
    response = client.post(
        PREFIX + "/jobs",
        headers=headers(settings),
        json={"job_id": "changed-engine", "preflight_id": pid},
    )
    assert response.status_code == 409 and "driver changed" in response.text


def test_engine_adapter_change_invalidates_preflight_even_with_same_native_driver(recapture):
    client, _, settings, _, _ = recapture
    pid = preflight(client, settings, upload(client, settings))
    (settings.engine_dir / "ffprobe").write_text("changed frame-inventory adapter\n")
    response = client.post(
        PREFIX + "/jobs",
        headers=headers(settings),
        json={"job_id": "changed-adapter", "preflight_id": pid},
    )
    assert response.status_code == 409 and "adapters changed" in response.text


def test_bash_launcher_pins_actual_python_helpers_not_only_the_launcher(recapture):
    client, _, settings, _, _ = recapture
    adapters = settings.root / "private-scripts"
    adapters.mkdir()
    entry = adapters / "engine.py"
    entry.write_text("# immutable entry\n")
    helper = adapters / "helper.py"
    helper.write_text("# initial helper\n")
    launcher = settings.engine_dir / "linux/colmap/bin/colmap"
    launcher.write_text("#!/usr/bin/env bash\nexec /usr/bin/python3 " + str(entry) + ' "$@"\n')
    pid = preflight(client, settings, upload(client, settings))
    helper.write_text("# changed helper after preflight\n")
    response = client.post(
        PREFIX + "/jobs",
        headers=headers(settings),
        json={"job_id": "drifted-helper", "preflight_id": pid},
    )
    assert response.status_code == 409 and "adapters changed" in response.text


def test_vocabulary_change_invalidates_preflight_even_with_same_native_driver(recapture):
    from gsplat_service.recapture_resources import VOCABULARY_PATH

    client, _, settings, _, _ = recapture
    vocabulary = settings.engine_dir / "linux/colmap" / VOCABULARY_PATH
    vocabulary.parent.mkdir(parents=True)
    vocabulary.write_bytes(b"verified fixture bytes")
    pid = preflight(client, settings, upload(client, settings))
    vocabulary.write_bytes(b"changed fixture bytes")
    response = client.post(
        PREFIX + "/jobs",
        headers=headers(settings),
        json={"job_id": "changed-vocabulary", "preflight_id": pid},
    )
    assert response.status_code == 409 and "adapters changed" in response.text


def test_quiet_native_process_is_timed_out_without_log_output(recapture):
    client, manager, settings, _, environment = recapture
    environment["RECAPTURE_TEST_MODE"] = "block"
    pid = preflight(client, settings, upload(client, settings))
    result = submit(client, manager, settings, pid)
    assert result["status"] == "failed" and result["error_code"] == "PROCESSING_TIMEOUT"
    assert result["error_display_code"] == "423" and "deadline" not in result["error"]
    assert "deadline" in manager.state("new-job")["error"]


def test_preflight_permits_real_long_video_decoder_inventory(recapture, monkeypatch):
    import gsplat_service.recapture_runtime as runtime

    client, _, settings, _, _ = recapture
    original = runtime.subprocess.run
    deadlines = []

    def run(*args, **kwargs):
        deadlines.append(kwargs["timeout"])
        return original(*args, **kwargs)

    monkeypatch.setattr(runtime.subprocess, "run", run)
    preflight(client, settings, upload(client, settings))
    assert deadlines == [settings.inspection_timeout_seconds]
    assert settings.inspection_timeout_seconds > 1800


def test_preflight_timeout_is_explicit_and_does_not_admit_a_job(recapture, monkeypatch):
    import gsplat_service.recapture_runtime as runtime

    client, _, settings, _, _ = recapture

    def timed_out(*args, **kwargs):
        raise runtime.subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(runtime.subprocess, "run", timed_out)
    response = client.post(
        PREFIX + "/preflight",
        headers=headers(settings),
        json={
            "source_id": "old-room",
            "upload_id": upload(client, settings),
            "model_condition": "good",
        },
    )
    assert response.status_code == 503 and "timed out" in response.text
    assert not list((settings.root / "jobs").iterdir())


def test_running_native_process_can_be_cancelled_and_not_publish(recapture):
    client, manager, settings, _, environment = recapture
    environment["RECAPTURE_TEST_MODE"] = "block"
    pid = preflight(client, settings, upload(client, settings))
    response = client.post(
        PREFIX + "/jobs",
        headers=headers(settings),
        json={"job_id": "cancel-job", "preflight_id": pid},
    )
    assert response.status_code == 202
    until = time.monotonic() + 5
    while "cancel-job" not in manager.processes and time.monotonic() < until:
        time.sleep(0.01)
    assert (
        client.post(PREFIX + "/jobs/cancel-job/cancel", headers=headers(settings)).status_code
        == 200
    )
    manager.futures["cancel-job"].result(timeout=5)
    state = client.get(PREFIX + "/jobs/cancel-job", headers=headers(settings)).json()
    assert state["status"] == "cancelled" and not state["artifacts"]


def test_definitive_native_crash_is_failed_not_left_waiting_24_hours(recapture):
    client, manager, settings, _, environment = recapture
    environment["RECAPTURE_TEST_MODE"] = "native-crash"
    pid = preflight(client, settings, upload(client, settings))
    result = submit(client, manager, settings, pid)
    assert result["status"] == "failed" and result["error_code"] == "NATIVE_ENGINE_CRASH"
    assert not result["artifacts"] and result["source_unchanged"]


def test_failed_native_is_stopped_before_gpu_lease_can_be_reused(recapture):
    client, manager, settings, _, environment = recapture
    environment["RECAPTURE_TEST_MODE"] = "native-crash"
    released = []

    @contextlib.contextmanager
    def lease(job):
        try:
            yield 0
        finally:
            assert manager.processes[job].poll() is not None
            released.append(job)

    manager.lease_factory = lease
    result = submit(
        client, manager, settings, preflight(client, settings, upload(client, settings))
    )
    assert result["status"] == "failed" and result["error_code"] == "NATIVE_ENGINE_CRASH"
    assert released == ["new-job"]


def test_upload_hash_limit_and_filenames(recapture):
    client, _, settings, _, _ = recapture
    assert (
        client.post(
            PREFIX + "/uploads",
            params={"filename": "../bad.zip"},
            headers=headers(settings),
            content=b"bad",
        ).status_code
        == 422
    )
    response = client.post(
        PREFIX + "/uploads",
        params={"filename": "new.mp4"},
        headers=headers(settings) | {"X-Content-SHA256": "0" * 64},
        content=b"wrong digest",
    )
    assert response.status_code == 422
    assert (
        client.post(
            PREFIX + "/uploads",
            params={"filename": "new.zip"},
            headers=headers(settings),
            content=b"not a zip",
        ).status_code
        == 422
    )


def test_zip_images_and_zip_traversal(recapture):
    client, manager, settings, _, _ = recapture
    image = io.BytesIO()
    Image.new("RGB", (20, 16), "red").save(image, format="PNG")

    def archive(unsafe):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as bundle:
            bundle.writestr("../bad.png" if unsafe else "images/0001.png", image.getvalue())
            bundle.writestr("images/0002.png", image.getvalue())
            bundle.writestr("images/Thumbs.db", b"metadata")
        return output.getvalue()

    assert (
        client.post(
            PREFIX + "/uploads",
            params={"filename": "images.zip"},
            headers=headers(settings),
            content=archive(True),
        ).status_code
        == 422
    )
    uid = upload(client, settings, archive(False), "images.zip")
    assert manager.upload_path(uid).is_dir()
    assert len(list(manager.upload_path(uid).glob("*.png"))) == 2
    assert (
        submit(client, manager, settings, preflight(client, settings, uid))["status"] == "completed"
    )


def test_scope_escape_and_unknown_fields_are_rejected(recapture, tmp_path):
    client, _, settings, _, _ = recapture
    registry = json.loads(settings.sources_manifest.read_text())
    registry["escape"] = {"path": str(tmp_path)}
    settings.sources_manifest.write_text(json.dumps(registry))
    uid = upload(client, settings)
    body = {"source_id": "escape", "upload_id": uid, "model_condition": "good"}
    assert (
        client.post(PREFIX + "/preflight", headers=headers(settings), json=body).status_code == 409
    )
    body.update(source_id="old-room", base_project="/etc")
    assert (
        client.post(PREFIX + "/preflight", headers=headers(settings), json=body).status_code == 422
    )


def test_zip_does_not_silently_drop_webp_that_native_core_cannot_read(recapture):
    client, _, settings, _, _ = recapture
    picture = io.BytesIO()
    Image.new("RGB", (20, 16), "green").save(picture, format="WEBP")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("001.webp", picture.getvalue())
        bundle.writestr("002.webp", picture.getvalue())
    response = client.post(
        PREFIX + "/uploads",
        params={"filename": "unsupported.zip"},
        headers=headers(settings),
        content=archive.getvalue(),
    )
    assert response.status_code == 422 and "JPEG/PNG" in response.text


def test_unpinned_ambient_recapture_profiles_are_not_inherited(recapture, monkeypatch):
    _, manager, settings, _, configured = recapture
    monkeypatch.setenv("SPLATCAPTURE_RECAPTURE_GPU_BA", "upstream-060-v1")
    monkeypatch.setenv("SPLATCAPTURE_RECAPTURE_RETRIEVAL_CACHE", "/foreign/cache")
    operation = settings.root / "preflights/environment-probe"
    env = manager.native_environment(3, operation=operation)
    assert "SPLATCAPTURE_RECAPTURE_GPU_BA" not in env
    assert "SPLATCAPTURE_RECAPTURE_RETRIEVAL_CACHE" not in env
    configured["SPLATCAPTURE_RECAPTURE_GPU_BA"] = "upstream-060-v1"
    assert (
        manager.native_environment(3, operation=operation)["SPLATCAPTURE_RECAPTURE_GPU_BA"]
        == "upstream-060-v1"
    )


def test_native_catalogs_are_per_operation_not_shared(recapture):
    _, manager, settings, _, _ = recapture
    one = settings.root / "jobs/one"
    two = settings.root / "preflights/two"
    a = manager.native_environment(operation=one)
    b = manager.native_environment(operation=two)
    assert a["XDG_DATA_HOME"] != b["XDG_DATA_HOME"]
    assert Path(a["XDG_DATA_HOME"]).is_relative_to(settings.root)
    assert "OOOSPLAT_MAIN_MAP_MATCHING_PROFILE" not in a


def test_source_inventory_accepts_only_the_existing_main_internal_cache_alias(recapture):
    from gsplat_service.recapture_runtime import source_inventory

    _, _, _, base, _ = recapture
    frames = base / "work/colmap_frames"
    frames.mkdir(parents=True)
    (frames / "frame.png").write_bytes(b"real original bytes")
    link = base / "work/colmap/splatcapture-two-level/input"
    link.parent.mkdir(parents=True)
    link.symlink_to(frames, target_is_directory=True)
    inventory = source_inventory(base)
    assert inventory["files"]["work/colmap/splatcapture-two-level/input"] == {
        "native_cache_alias": "work/colmap_frames"
    }
    assert "work/colmap_frames/frame.png" in inventory["files"]


def test_source_inventory_rejects_external_links_even_in_the_cache_slot(recapture, tmp_path):
    from gsplat_service.recapture_runtime import source_inventory

    _, _, _, base, _ = recapture
    link = base / "work/colmap/splatcapture-two-level/input"
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="unapproved"):
        source_inventory(base)


def test_gpu_wait_freezes_processing_time_but_records_queue_wait(recapture):
    import threading

    client, manager, settings, _, _ = recapture
    release = threading.Event()

    @contextlib.contextmanager
    def wait_for_test_gpu(_job):
        assert release.wait(timeout=5)
        yield 0

    manager.lease_factory = wait_for_test_gpu
    pid = preflight(client, settings, upload(client, settings))
    assert (
        client.post(
            PREFIX + "/jobs",
            headers=headers(settings),
            json={"job_id": "waiting-job", "preflight_id": pid},
        ).status_code
        == 202
    )
    until = time.monotonic() + 3
    while manager.state("waiting-job")["stage"] != "waiting_gpu" and time.monotonic() < until:
        time.sleep(0.01)
    a = client.get(PREFIX + "/jobs/waiting-job", headers=headers(settings)).json()
    time.sleep(0.1)
    b = client.get(PREFIX + "/jobs/waiting-job", headers=headers(settings)).json()
    release.set()
    manager.futures["waiting-job"].result(timeout=5)
    assert a["status"] == b["status"] == "queued"
    assert a["processing_seconds"] == b["processing_seconds"]
    assert b["queue_wait_seconds"] > a["queue_wait_seconds"]
