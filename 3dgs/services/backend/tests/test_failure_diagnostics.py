from __future__ import annotations

import json

import pytest
from test_external_protocol import TOKEN, external_request, make_service

from gsplat_service.external_protocol import ExternalJobIO
from gsplat_service.failure_diagnostics import log_tail, preserve, redact
from gsplat_service.models import ExternalJob, Job
from gsplat_service.pipeline import PipelineError, PipelineRunner
from gsplat_service.public_errors import CATALOG


def test_all_public_reconstruction_error_messages_are_english():
    assert len(CATALOG) == 21
    for row in CATALOG.values():
        assert row["message"].isascii()
        assert row["message"].endswith(".")


def test_diagnostics_are_bounded_private_and_scrubbed(tmp_path):
    root = tmp_path / "job"
    (root / "logs").mkdir(parents=True)
    (root / "logs/worker-pipeline.log").write_text(
        "old output\n" * 300
        + "Traceback: https://storage.test/source?signature=PRIVATE_URL\n"
        + "Authorization: Bearer PRIVATE_BEARER\n"
        + 'password="PRIVATE_PASSWORD" accessToken=PRIVATE_TOKEN\n'
        + "RuntimeError: candidate decoder count mismatch\n"
    )
    tail = log_tail(root / "logs/worker-pipeline.log", 512)
    assert len(tail.encode()) <= 512
    assert "candidate decoder count mismatch" in tail
    assert "PRIVATE_" not in tail
    archive = preserve(root, "a" * 32, "extracting_frames", PipelineError(tail))
    assert archive.stat().st_mode & 0o777 == 0o700
    for item in archive.iterdir():
        assert item.stat().st_mode & 0o777 == 0o600
        assert "PRIVATE_" not in item.read_text()
    assert json.loads((archive / "failure.json").read_text())["stage"] == "extracting_frames"


def test_log_archive_never_follows_symlinks(tmp_path):
    (tmp_path / "secret").write_text("PRIVATE_SECRET")
    (tmp_path / "log").symlink_to(tmp_path / "secret")
    assert log_tail(tmp_path / "log") == ""
    (tmp_path / "failure-diagnostics").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        preserve(tmp_path, "a" * 32, "extracting_frames", PipelineError("failed"))


def test_cleanup_retains_only_diagnostics_and_normal_delete_removes_them(tmp_path):
    root = tmp_path / "job"
    (root / "logs").mkdir(parents=True)
    (root / "logs/worker-pipeline.log").write_text("decoder failure\n")
    (root / "source").mkdir()
    (root / "source/input.mp4").write_bytes(b"large input")
    archive = preserve(root, "a" * 32, "extracting_frames", PipelineError("failed"))
    ExternalJobIO.purge_workspace(root, preserve_failure_logs=True)
    assert list(root.iterdir()) == [archive]
    assert "decoder failure" in (archive / "worker-pipeline.log").read_text()
    ExternalJobIO.purge_workspace(root)
    assert not root.exists()


def test_external_pipeline_failure_keeps_real_traceback_after_callback(tmp_path, monkeypatch):
    source = tmp_path / "input.mp4"
    source.write_bytes(b"video")
    client, settings, _ = make_service(tmp_path)
    pipeline = tmp_path / "tools/scripts/fail.sh"
    pipeline.parent.mkdir(parents=True)
    pipeline.write_text(
        "#!/usr/bin/env bash\n"
        "printf '@@GSPLAT_EVENT\\textracting_frames\\t0\\tBest-N\\n'\n"
        "printf 'RuntimeError: decoded 19 frames, expected 20\\n' >&2\n"
        "exit 1\n"
    )
    settings.worldmirror_pipeline_script = pipeline

    def download(self, job_id, directory):
        destination = directory / "input.mp4"
        destination.write_bytes(b"video")
        return destination

    monkeypatch.setattr(ExternalJobIO, "download_source", download)
    callbacks = []
    monkeypatch.setattr(
        ExternalJobIO, "_send_callback", lambda self, request, body: callbacks.append(body),
    )
    with client:
        request = external_request(source)
        accepted = client.post(
            "/v1/3dgs/jobs", json=request,
            headers={"Authorization": f"Bearer {TOKEN}"},
        ).json()
        job_id = accepted["external_job_id"]
        with pytest.raises(PipelineError, match="decoded 19 frames, expected 20"):
            PipelineRunner(settings, client.app.state.session_factory).run(job_id)
        root = settings.jobs_dir / job_id
        assert [item.name for item in root.iterdir()] == ["failure-diagnostics"]
        archive = root / "failure-diagnostics"
        assert "decoded 19 frames" in (archive / "worker-pipeline.log").read_text()
        assert callbacks[-1]["status"] == "failed"
        failure = callbacks[-1]["error"]
        assert failure["code"] == "INPUT_PREPARATION_FAILED"
        assert failure["display_code"] == "405" and failure["retryable"]
        assert "decoded" not in failure["message"]
        response = client.get("/v1/3dgs/jobs/" + request["job_id"],
                              headers={"Authorization": f"Bearer {TOKEN}"})
        assert response.json()["error_message"] == failure["message"]
        assert response.json()["error_display_code"] == "405"
        with client.app.state.session_factory() as session:
            job = session.get(Job, job_id)
            assert job.status == "failed"
            assert "decoded 19 frames" in job.error_message
            assert session.get(ExternalJob, request["job_id"]).request_json is None


def test_historical_sfm_exception_is_not_in_public_status_or_events(tmp_path, sample_video):
    from gsplat_service.models import JobEvent

    client, _, _ = make_service(tmp_path)
    body = external_request(sample_video)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    diagnostic = ("Traceback: /data/private/job.py\nAuthorization: Bearer OLD_SECRET\n"
                  "ValueError: Main-map poses/calibration provide no valid learned-feature 3D tracks")
    with client:
        job_id = client.post("/v1/3dgs/jobs", json=body, headers=headers).json()["external_job_id"]
        with client.app.state.session_factory() as session:
            job = session.get(Job, job_id)
            job.owner = "admin"
            job.status = job.stage = "failed"
            job.error_message = diagnostic
            job.error_code = "pipeline_failed"
            session.add(JobEvent(job_id=job_id, sequence=99, kind="log", level="info",
                                 stage="colmap", progress=51, message=diagnostic))
            session.add(JobEvent(job_id=job_id, sequence=100, kind="stage", level="error",
                                 stage="failed", progress=51, message=diagnostic))
            session.commit()
        snapshot = client.get("/v1/3dgs/jobs/" + body["job_id"], headers=headers)
        assert snapshot.json()["error_display_code"] == "411"
        assert snapshot.json()["error_code"] == "SFM_FAILED"
        owner = client.post("/api/v1/auth/token", json={"username": "admin", "password": "test-password"})
        assert owner.status_code == 200, owner.text
        owner_headers = {"Authorization": "Bearer " + owner.json()["access_token"]}
        for path in ("/api/v1/jobs/" + job_id, "/api/v1/jobs/" + job_id + "/event-log",
                     "/api/v1/jobs/" + job_id + "/events"):
            response = client.get(path, headers=owner_headers)
            assert response.status_code == 200, response.text
            assert "Could not determine enough camera positions." in response.text
            assert "Traceback" not in response.text and "OLD_SECRET" not in response.text
        with client.app.state.session_factory() as session:
            assert session.get(Job, job_id).error_message == diagnostic


def test_archive_write_failure_preserves_original_and_does_not_mask_error(tmp_path, monkeypatch):
    source = tmp_path / "input.mp4"
    source.write_bytes(b"video")
    client, settings, _ = make_service(tmp_path)
    pipeline = tmp_path / "fail.sh"
    pipeline.touch()
    settings.worldmirror_pipeline_script = pipeline

    def download(self, job_id, directory):
        destination = directory / "input.mp4"
        destination.write_bytes(b"video")
        return destination

    def fail(job_id, command, environment, log_path, iterations):
        log_path.write_text("original traceback")
        raise PipelineError("original error")

    monkeypatch.setattr(ExternalJobIO, "download_source", download)
    monkeypatch.setattr(ExternalJobIO, "_send_callback", lambda *args: None)
    monkeypatch.setattr(
        "gsplat_service.pipeline.preserve_failure_diagnostics",
        lambda *args: (_ for _ in ()).throw(OSError("disk full")),
    )
    with client:
        accepted = client.post(
            "/v1/3dgs/jobs", json=external_request(source),
            headers={"Authorization": f"Bearer {TOKEN}"},
        ).json()
        runner = PipelineRunner(settings, client.app.state.session_factory)
        monkeypatch.setattr(runner, "_run_pipeline_process", fail)
        with pytest.raises(PipelineError, match="original error"):
            runner.run(accepted["external_job_id"])
        log = settings.jobs_dir / accepted["external_job_id"] / "logs/worker-pipeline.log"
        assert log.exists()


def test_redaction_handles_json_and_jwt():
    value = redact('{"accessToken":"PRIVATE","url":"https://test/?signature=PRIVATE"} '
                   'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature')
    assert "PRIVATE" not in value
    assert "eyJ" not in value
