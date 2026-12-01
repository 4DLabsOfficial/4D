from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from test_external_protocol import TOKEN, external_request, make_service

from gsplat_service.external_protocol import (
    ExternalCallbackDeliveryError,
    ExternalJobIO,
    ExternalProtocolError,
)
from gsplat_service.models import ExternalJob, Job
from gsplat_service.ooosplat_experiment import OOOSplatPreset
from gsplat_service.pipeline import PipelineRunner
from gsplat_service.publication_recovery import load_manifest, retry_publication
from gsplat_service.schemas import ExternalJobRequest


@pytest.fixture
def publication(tmp_path, monkeypatch):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    client, settings, queued = make_service(tmp_path)
    settings.external_upload_attempts = 3
    settings.external_callback_attempts = 2
    monkeypatch.setattr("gsplat_service.external_protocol.time.sleep", lambda seconds: None)
    with client:
        body = external_request(source)
        job_id = client.post(
            "/v1/3dgs/jobs", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
        ).json()["external_job_id"]
        root = settings.jobs_dir / job_id
        (root / "results").mkdir(parents=True)
        (root / "output").mkdir()
        files = {
            "gaussian_ply": root / "results/model.ply",
            "gaussian_sog": root / "output/model.sog",
            "preview_video": root / "results/trajectory_color.mp4",
        }
        payloads = {role: ("complete-" + role).encode() for role in files}
        for role, path in files.items():
            path.write_bytes(payloads[role])
        summary = root / "summary.json"
        summary.write_text("{}")
        with client.app.state.session_factory() as session:
            job = session.get(Job, job_id)
            job.status, job.stage, job.progress = "running", "exporting", 96.9
            session.commit()
        cloud = SimpleNamespace(
            puts=[],
            callbacks=[],
            plan_calls=0,
            put_failures=0,
            plan_failures=0,
            put_status=None,
            callback_failures=0,
        )

        class CloudClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def request(self, method, url, headers, json=None, content=None):
                request = httpx.Request(method, url)
                if url == body["upload"]["url"]:
                    cloud.plan_calls += 1
                    if cloud.plan_failures:
                        cloud.plan_failures -= 1
                        return httpx.Response(503, request=request)
                    return httpx.Response(
                        200,
                        json={
                            "accepted": True,
                            "job_id": body["job_id"],
                            "files": [
                                dict(
                                    item,
                                    method="PUT",
                                    object_key="derived/" + item["relative_path"],
                                    url="https://storage.test/"
                                    + item["role"]
                                    + "?signature=DO_NOT_LOG",
                                    headers={},
                                )
                                for item in json["outputs"]
                            ],
                        },
                        request=request,
                    )
                if method == "PUT":
                    role = url.split("/")[-1].split("?")[0]
                    if role == "gaussian_ply" and cloud.put_failures:
                        cloud.put_failures -= 1
                        next(iter(content))  # Consume a failed stream before replay.
                        raise httpx.WriteTimeout("write timeout " + url)
                    if cloud.put_status:
                        return httpx.Response(cloud.put_status, request=request)
                    cloud.puts.append((role, b"".join(content)))
                    return httpx.Response(200, request=request)
                assert url == body["callback"]["url"]
                cloud.callbacks.append(json)
                if cloud.callback_failures:
                    cloud.callback_failures -= 1
                    raise httpx.ConnectError("temporary callback failure")
                return httpx.Response(200, json={"accepted": True}, request=request)

        monkeypatch.setattr("gsplat_service.external_protocol.httpx.Client", CloudClient)
        io = ExternalJobIO(settings, client.app.state.session_factory)
        yield SimpleNamespace(
            client=client,
            settings=settings,
            factory=client.app.state.session_factory,
            body=body,
            job_id=job_id,
            root=root,
            files=files,
            summary=summary,
            cloud=cloud,
            io=io,
            payloads=payloads,
            queued=queued,
        )


def publish(p):
    return p.io.publish(p.job_id, p.files, started_at=None, summary_path=p.summary)


def failed(p):
    with p.factory() as session:
        job = session.get(Job, p.job_id)
        job.status = job.stage = "failed"
        session.commit()


def test_put_timeout_reopens_complete_file_and_never_logs_signed_url(publication):
    p = publication
    p.cloud.put_failures = 1
    publish(p)
    assert dict(p.cloud.puts) == p.payloads
    assert p.cloud.callbacks[-1]["status"] == "success"
    manifest = (p.root / "publish-recovery.json").read_text()
    assert "DO_NOT_LOG" not in manifest and "callback-token" not in manifest


def test_upload_url_endpoint_retries_transient_failure(publication):
    p = publication
    p.cloud.plan_failures = 1
    publish(p)
    assert p.cloud.plan_calls == 2 and len(p.cloud.puts) == 3


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_auth_and_protocol_rejection_is_not_blindly_retried(publication, status):
    p = publication
    p.cloud.put_status = status
    with pytest.raises(ExternalProtocolError, match=f"HTTP {status}") as error:
        publish(p)
    assert "DO_NOT_LOG" not in str(error.value)
    assert not p.cloud.callbacks
    assert all(path.is_file() for path in p.files.values())


def test_exhausted_upload_can_be_recovered_without_retraining(publication):
    p = publication
    p.cloud.put_failures = 3
    with pytest.raises(ExternalProtocolError, match="after 3 attempts"):
        publish(p)
    p.io.callback_failure(
        p.job_id,
        ExternalProtocolError("upload exhausted", "OUTPUT_UPLOAD_FAILED"),
        preserve_request=True,
    )
    failed(p)
    with p.factory() as session:
        assert session.get(ExternalJob, p.body["job_id"]).request_json is not None
    result = retry_publication(p.settings, p.factory, p.body["job_id"])
    assert result["training_restarted"] is False
    assert dict(p.cloud.puts) == p.payloads
    assert len(p.queued) == 1, "Publication recovery must not queue another GPU job"
    assert not p.root.exists()
    with p.factory() as session:
        assert session.get(Job, p.job_id).status == "completed"
        assert session.get(ExternalJob, p.body["job_id"]).request_json is None


def test_recapture_publication_recovery_keeps_complete_cache(publication):
    from test_recapture_cache import fixture
    from gsplat_service.recapture_cache import latest

    p=publication
    p.settings.recapture_enabled=True
    fixture(p.settings,p.job_id,marker=p.payloads['gaussian_ply'],dataset=104)
    p.cloud.put_failures=3
    with pytest.raises(ExternalProtocolError):publish(p)
    p.io.callback_failure(p.job_id,ExternalProtocolError('upload exhausted','OUTPUT_UPLOAD_FAILED'),preserve_request=True)
    failed(p)
    result=retry_publication(p.settings,p.factory,p.body['job_id'])
    assert result['status']=='completed' and result['training_restarted'] is False
    assert p.root.is_dir() and (p.root/'ooosplat/native/work/colmap/database.db').is_file()
    assert latest(p.settings,104)['source_job_id']==p.job_id


def test_recovered_original_replaces_cache_but_keeps_latest_recapture(publication):
    from test_recapture_cache import fixture
    from gsplat_service.recapture_cache import latest, promote, root, source
    from gsplat_service.recapture_retention import maintain
    from gsplat_service.recapture_runtime import read, save

    p = publication
    p.settings.recapture_enabled = True
    fixture(p.settings, 'original', dataset=104, sequence=1)
    promote(p.settings, 'original')
    fixture(p.settings, 'child', dataset=105, sequence=2)
    path = root(p.settings) / 'sources/child/manifest.json'
    item = read(path)
    item.update(root_source_job_id='original', root_dataset_id=104, is_recapture=True)
    save(path, item)
    promote(p.settings, 'child')
    child_sha = source(p.settings, 'child')['model_sha256']
    fixture(p.settings, p.job_id, marker=p.payloads['gaussian_ply'], dataset=104, sequence=10)
    p.cloud.put_failures = 3
    with pytest.raises(ExternalProtocolError):
        publish(p)
    p.io.callback_failure(p.job_id, ExternalProtocolError('upload exhausted', 'OUTPUT_UPLOAD_FAILED'),
                          preserve_request=True)
    failed(p)
    assert latest(p.settings, 104)['source_job_id'] == 'original'
    assert maintain(p.settings, p.factory)['deleted_originals'] == []
    result = retry_publication(p.settings, p.factory, p.body['job_id'])
    assert result['status'] == 'completed' and result['training_restarted'] is False
    assert latest(p.settings, 104)['source_job_id'] == p.job_id
    assert maintain(p.settings, p.factory)['deleted_originals'] == ['original']
    assert not (p.settings.jobs_dir / 'original').exists()
    assert source(p.settings, 'child')['model_sha256'] == child_sha
    assert latest(p.settings, 105)['source_job_id'] == p.job_id


def test_callback_failure_also_keeps_recoverable_outputs(publication):
    p = publication
    p.cloud.callback_failures = 2
    with pytest.raises(ExternalCallbackDeliveryError):
        publish(p)
    failed(p)
    assert all(path.is_file() for path in p.files.values())
    assert retry_publication(p.settings, p.factory, p.job_id)["status"] == "completed"


def test_recovery_verifies_retained_bytes_before_network(publication):
    p = publication
    p.cloud.put_status = 403
    with pytest.raises(ExternalProtocolError):
        publish(p)
    failed(p)
    p.files["gaussian_ply"].write_bytes(b"X" * len(p.payloads["gaussian_ply"]))
    before = p.cloud.plan_calls
    with pytest.raises(ValueError, match="MD5"):
        retry_publication(p.settings, p.factory, p.job_id)
    assert p.cloud.plan_calls == before


def test_recovery_rejects_newer_dataset_reconstruction(publication):
    p = publication
    p.cloud.put_status = 403
    with pytest.raises(ExternalProtocolError):
        publish(p)
    failed(p)
    source = p.root.parent.parent.parent / "source.mp4"
    source.write_bytes(b"source")
    body = external_request(source, job_id="3dgs_104_newer")
    p.client.post("/v1/3dgs/jobs", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    with pytest.raises(ValueError, match="newer"):
        retry_publication(p.settings, p.factory, p.job_id)


@pytest.mark.parametrize(
    "status,cancelled", [("running", False), ("failed", True), ("cancelled", True)]
)
def test_recovery_rejects_active_or_cancelled_jobs(publication, status, cancelled):
    p = publication
    with p.factory() as session:
        job = session.get(Job, p.job_id)
        job.status = status
        job.cancel_requested = cancelled
        session.commit()
    with pytest.raises(ValueError, match="failed, non-cancelled"):
        retry_publication(p.settings, p.factory, p.job_id)


def test_completed_recovery_is_idempotent_without_network(publication):
    p = publication
    with p.factory() as session:
        job = session.get(Job, p.job_id)
        job.status = "completed"
        session.commit()
    assert retry_publication(p.settings, p.factory, p.job_id)["already_completed"] is True
    assert p.cloud.plan_calls == 0


def test_fresh_credentials_must_match_exact_job(publication):
    p = publication
    failed(p)
    body = dict(p.body, job_id="wrong-platform-job")
    with pytest.raises(ValueError, match="exact platform job"):
        retry_publication(
            p.settings, p.factory, p.job_id, fresh_request=ExternalJobRequest.model_validate(body)
        )


def test_manifest_rejects_path_escape(publication):
    p = publication
    p.cloud.put_status = 403
    with pytest.raises(ExternalProtocolError):
        publish(p)
    path = p.root / "publish-recovery.json"
    body = json.loads(path.read_text())
    body["artifacts"]["gaussian_ply"]["path"] = "../escape.ply"
    (p.root.parent / "escape.ply").write_bytes(p.payloads["gaussian_ply"])
    path.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="path or size"):
        load_manifest(p.root, p.job_id, p.body["job_id"], "104")


def test_pipeline_failure_retains_outputs_and_retry_does_not_call_trainer(publication, monkeypatch):
    p = publication
    seed = p.root.with_name("seed-artifacts")
    p.root.rename(seed)
    with p.factory() as session:
        job = session.get(Job, p.job_id)
        job.status = "queued"
        session.commit()
    p.settings.worldmirror_pipeline_script = seed / "fake.sh"
    p.settings.worldmirror_pipeline_script.touch()

    def download(self, job_id, directory):
        target = directory / "input.mp4"
        target.write_bytes(b"source")
        return target

    monkeypatch.setattr(ExternalJobIO, "download_source", download)
    runner = PipelineRunner(
        p.settings, p.factory, preset_override=OOOSplatPreset.for_job("reconstruction")
    )
    trained = []

    def train(job_id, command, environment, log_path, iterations):
        trained.append(job_id)
        (p.root / "results").mkdir()
        (p.root / "results/model.ply").write_bytes(p.payloads["gaussian_ply"])
        (p.root / "results/trajectory_color.mp4").write_bytes(p.payloads["preview_video"])
        (p.root / "summary.json").write_text("{}")

    monkeypatch.setattr(runner, "_run_pipeline_process", train)
    monkeypatch.setattr(
        runner,
        "_run_sog_conversion",
        lambda job_id, model, sog: sog.write_bytes(p.payloads["gaussian_sog"]),
    )
    p.cloud.put_status = 503
    with pytest.raises(ExternalProtocolError):
        runner.run(p.job_id)
    assert (p.root / "publish-recovery.json").exists()
    assert (p.root / "results/model.ply").exists()
    p.cloud.put_status = None
    assert retry_publication(p.settings, p.factory, p.job_id)["status"] == "completed"
    assert trained == [p.job_id]


def test_recovery_accepts_fresh_credentials_after_terminal_scrub(publication):
    p = publication
    p.cloud.put_status = 403
    with pytest.raises(ExternalProtocolError):
        publish(p)
    failed(p)
    with p.factory() as session:
        session.get(ExternalJob, p.body["job_id"]).request_json = None
        session.commit()
    with pytest.raises(ValueError, match="fresh request"):
        retry_publication(p.settings, p.factory, p.job_id)
    p.cloud.put_status = None
    result = retry_publication(
        p.settings, p.factory, p.job_id, fresh_request=ExternalJobRequest.model_validate(p.body)
    )
    assert result["status"] == "completed" and result["training_restarted"] is False


def test_cancellation_during_recovery_is_not_overwritten_as_failed(publication, monkeypatch):
    from gsplat_service.pipeline import JobCancelled

    p = publication
    p.cloud.put_status = 403
    with pytest.raises(ExternalProtocolError):
        publish(p)
    failed(p)

    def cancelled(self, *args, **kwargs):
        with p.factory() as session:
            session.get(Job, p.job_id).cancel_requested = True
            session.commit()
        raise JobCancelled("cancelled by platform")

    monkeypatch.setattr(ExternalJobIO, "_publication_request", cancelled)
    assert retry_publication(p.settings, p.factory, p.job_id)["status"] == "cancelled"
    with p.factory() as session:
        assert session.get(Job, p.job_id).status == "cancelled"
        assert session.get(ExternalJob, p.body["job_id"]).request_json is None
