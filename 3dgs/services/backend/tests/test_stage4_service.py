"""Real API + database + systemd orchestration; mock only expensive algorithms."""

import json
import os
import shutil
import sys
import time

import pytest

from gsplat_service.media import sha256_file
from gsplat_service.models import ExternalJob, Job, Upload
from gsplat_service.stage4_resources import GPUState
from gsplat_service.stage4_service import Stage4Service

ALGORITHM = r'''
import json, os, shutil, struct, sys, zipfile
from pathlib import Path
source, root = Path(sys.argv[1]), Path(sys.argv[2])
phase = os.environ['SCENE_HYBRID_PHASE']
def put(path, data):
    path = root/path; path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
ply = (b'ply\nformat binary_little_endian 1.0\nelement vertex 1\n'
       b'property float x\nend_header\n'+struct.pack('<f',1.))
if phase == 'prepare':
    put('stage4.prepared', str(source)+'\n1\n')
    names = ['wm_frame_00000000.png','wm_frame_00000001.png']
    for name in names: put('frames/dense/'+name, b'test-image')
    put('frames/manifest.json', json.dumps({'database_image_order':names,'input_kind':'video'}))
elif phase == 'worldmirror':
    put('worldmirror/gaussians.ply', ply)
    for name in ['images.bin','cameras.bin']: put('worldmirror/sparse/0/'+name, struct.pack('<Q',2))
elif phase in ('features','matching'):
    put('registration/phase.json', json.dumps({'phase':phase}))
    put('registration/database.db', 'test-sfm')
elif phase == 'mapping':
    report = {'registered_images':2,'mean_reprojection_error':0.5}
    put('registration/registration.json', json.dumps(report))
    put('stage4.training.env','completed')
elif phase == 'training':
    for rank in range(4):
        path = root/f'refined/ckpts/ckpt_9999_rank{rank}.pt'
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path,'w') as z: z.writestr('data.pkl', 'test-tensors')
elif phase == 'merge':
    put('results/model.ply', ply); put('results/checkpoint.pt','test-checkpoint')
elif phase == 'render':
    put('summary.json', json.dumps({'validation':{'psnr':20},'gaussians':1}))
    shutil.copyfile(source,root/'results/trajectory_color.mp4')
else: raise ValueError(phase)
event = 'training' if phase=='training' else 'reconstructing'
print('@@GSPLAT_EVENT\t'+event+'\t100\ttest stage complete')
'''


@pytest.fixture
def six_card_service(service, tmp_path):
    client, settings, _ = service
    settings.stage4_enabled = True
    settings.stage4_min_free_ram_mib = 1024
    settings.stage4_min_free_disk_gib = 1
    settings.scene_gpu_lock_file = tmp_path / "compatibility.lock"
    settings.scene_gpus = "0,1,2,3"
    helper = tmp_path / "algorithm.py"
    helper.write_text(ALGORITHM)
    script = tmp_path / "scripts/run_scene_hybrid_experiment.sh"
    script.parent.mkdir()
    script.write_text(f'#!/bin/bash\nexec "{sys.executable}" "{helper}" "$@"\n')
    settings.worldmirror_pipeline_script = script
    transform = tmp_path / "splat-transform"
    transform.write_text(f"#!{sys.executable}\n" +
                         "import sys,zipfile\nwith zipfile.ZipFile(sys.argv[-1],'w') as z: "
                         "z.writestr('meta.json','{}')\n")
    transform.chmod(0o700)
    settings.splat_transform_bin = str(transform)
    settings.require_sog = True
    engine = Stage4Service(
        settings, client.app.state.session_factory,
        gpu_probe=lambda: [GPUState(str(i), f"GPU-test{i}", 40000, frozenset()) for i in range(6)],
    )
    try:
        yield client, settings, engine
    finally:
        for row in engine.store.snapshot()["stages"]:
            if row["process_identity"]:
                identity = json.loads(row["process_identity"])
                try:
                    engine.processes.cancel(identity)
                except (OSError, RuntimeError):
                    pass
        engine.close()


def submit_video(client, settings, auth_headers, sample_video):
    response = client.post("/api/v1/uploads", headers=auth_headers, json={
        "filename": "sample.mp4", "size_bytes": sample_video.stat().st_size,
        "content_type": "video/mp4",
    })
    assert response.status_code == 201, response.text
    upload_id = response.json()["id"]
    path = settings.upload_dir / upload_id
    shutil.copy2(sample_video, path)
    with client.app.state.session_factory() as session:
        upload = session.get(Upload, upload_id)
        upload.status = "ready"
        upload.storage_path = str(path)
        upload.actual_sha256 = sha256_file(path)
        session.commit()
    result = client.post("/api/v1/jobs", headers=auth_headers, json={"upload_id": upload_id})
    assert result.status_code == 202, result.text
    return result.json()["id"]


@pytest.mark.skipif(os.environ.get("STAGE4_SYSTEMD_TEST") != "1", reason="requires user systemd")
def test_real_api_to_stage_queue_to_ply_sog_mp4(six_card_service, auth_headers, sample_video):
    client, settings, engine = six_card_service
    job_id = submit_video(client, settings, auth_headers, sample_video)
    deadline = time.monotonic() + 50
    job = None
    while time.monotonic() < deadline:
        report = engine.tick()
        assert not report["errors"], report
        job = client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers).json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.1)
    assert job["status"] == "completed", (job, engine.store.snapshot())
    assert {artifact["kind"] for artifact in job["artifacts"]} >= {
        "source_ply", "mobile_sog", "preview_video", "checkpoint", "summary",
    }
    assert client.get("/api/v1/health/ready").status_code == 200
    snapshot = engine.store.snapshot()
    assert not snapshot["leases"]
    assert all(row["status"] == "completed" for row in snapshot["stages"])
    assert all(set(json.loads(row["gpus"])) <= set("012345") for row in snapshot["stages"])


@pytest.mark.skipif(os.environ.get("STAGE4_SYSTEMD_TEST") != "1", reason="requires user systemd")
def test_stage5_api_keeps_sfm_but_leases_one_worldmirror_gpu(
    six_card_service, auth_headers, sample_video,
):
    client, settings, _ = six_card_service
    settings.reconstruction_variant = "stage5"
    engine = Stage4Service(
        settings, client.app.state.session_factory,
        gpu_probe=lambda: [GPUState(str(i), f"GPU-test{i}", 40000, frozenset())
                           for i in range(6)],
    )
    try:
        job_id = submit_video(client, settings, auth_headers, sample_video)
        deadline = time.monotonic() + 50
        job = None
        while time.monotonic() < deadline:
            report = engine.tick()
            assert not report["errors"], report
            job = client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers).json()
            if job["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.1)
        assert job["status"] == "completed", (job, engine.store.snapshot())
        assert client.get("/api/v1/health/ready").status_code == 200
        rows = engine.store.snapshot()["stages"]
        assert [row["stage"] for row in rows] == [stage.name for stage in engine.stages]
        wm = next(row for row in rows if row["stage"] == "worldmirror")
        training = next(row for row in rows if row["stage"] == "training")
        assert json.loads(wm["gpus"]) == ["4"]
        assert json.loads(training["gpus"]) == ["0", "1", "2", "3"]
        plan = json.loads((settings.data_root / "stage5/plans" / f"{job_id}.json").read_text())
        assert plan["environment"]["WORLDMIRROR_GPUS"] == "4"
        assert plan["environment"]["WORLDMIRROR_MAX_FRAMES"] == "32"
        assert plan["environment"]["GSPLAT_BATCH_SIZE"] == "2"
    finally:
        engine.close()


def test_cancelled_queue_never_launches(six_card_service, auth_headers, sample_video):
    client, settings, engine = six_card_service
    job_id = submit_video(client, settings, auth_headers, sample_video)
    assert client.post(f"/api/v1/jobs/{job_id}/cancel", headers=auth_headers).status_code == 200
    assert not engine.tick()["launched"]
    assert not (settings.jobs_dir / job_id).exists()


def test_legacy_exclusive_lock_defers_gpu_phases(six_card_service):
    import fcntl

    _, settings, engine = six_card_service
    with settings.scene_gpu_lock_file.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert engine.unavailable() == set("012345")
    assert engine.unavailable() == set()


def test_disable_count_cap_keeps_resource_backpressure(six_card_service, monkeypatch):
    _, settings, engine = six_card_service
    # Two older mapped jobs must not make otherwise idle upstream GPUs unusable
    # in resource-bounded mode; older ready stages still win in SchedulerStore.
    for index in range(3):
        engine.store.submit(f"job{index}")
    with engine.store.transaction() as db:
        db.execute("UPDATE stage_runs SET status='completed' "
                   "WHERE job_id IN ('job0','job1') AND ordinal<=4")
    settings.stage4_upstream_backlog = 2
    assert ("job2", "worldmirror") in engine.blocked_runs()
    settings.stage4_upstream_backlog = 0
    assert ("job2", "worldmirror") not in engine.blocked_runs()
    assert ("job2", "prepare") not in engine.blocked_runs()
    # Count cap disabled is never permission to ignore real disk pressure.
    usage = shutil.disk_usage(settings.data_root)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: type(usage)(usage.total, usage.used, 0))
    assert ("job2", "worldmirror") in engine.blocked_runs()
    assert ("job2", "prepare") in engine.blocked_runs()
    assert ("job0", "training") in engine.blocked_runs()


@pytest.mark.parametrize("cloud,ack,status,removed", [
    (False, "success", "completed", False),
    (True, "pending", "completed", False),
    (True, "success", "running", False),
    (True, "success", "completed", True),
])
def test_cloud_cleanup_only_after_publish_ack(
    six_card_service, auth_headers, sample_video, cloud, ack, status, removed,
):
    client, settings, engine = six_card_service
    job_id = submit_video(client, settings, auth_headers, sample_video)
    project = settings.jobs_dir / job_id
    project.mkdir()
    (project / "result").write_text("test artifact")
    with client.app.state.session_factory() as session:
        job = session.get(Job, job_id)
        job.status = status
        if cloud:
            job.external_job = ExternalJob(
                platform_job_id="test-cloud-" + job_id, dataset_id="test", dataset_name="test",
                status="completed", callback_status=ack,
            )
        session.commit()
    engine._cleanup_published_external()
    engine._cleanup_published_external()
    assert project.exists() != removed
