import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_external_protocol import TOKEN, external_request, make_service

from gsplat_service.api import create_app
from gsplat_service.models import ExternalJob, Job, PlatformQualitySelection, Upload
from gsplat_service.schemas import ExternalJobRequest
from gsplat_service.source_reuse import identity


def test_shared_backend_isolates_transport_tokens_jobs_quality_and_source_cache(
    tmp_path, sample_video
):
    _, settings, _ = make_service(tmp_path)
    backend_token = "shared-bridge-fixture-secret-0123456789"
    settings.mq_bridge_api_token = type(settings.mq_bridge_api_token)(backend_token)
    enqueued = []
    service = create_app(settings, enqueue_job=lambda job_id: enqueued.append(job_id) or job_id)
    old_headers = {"Authorization": f"Bearer {TOKEN}"}
    mq_headers = {"Authorization": f"Bearer {backend_token}"}
    endpoint = "/v1/3dgs/jobs"
    original = external_request(sample_video, job_id="http-fixture")
    mq = {
        **original,
        "job_id": "mq-fixture",
        "result_transport": "rocketmq",
        "callback": {"method": "POST", "url": "http://127.0.0.1:18766/result/mq-fixture"},
    }
    assert identity(ExternalJobRequest.model_validate(original)) != identity(
        ExternalJobRequest.model_validate(mq)
    )
    with TestClient(service) as client:
        with service.state.session_factory() as session:
            session.add(PlatformQualitySelection(dataset_id="104", quality="fast"))
            session.commit()
        assert client.post(endpoint, headers=old_headers, json=mq).status_code == 403
        assert client.post(endpoint, headers=mq_headers, json=original).status_code == 403
        old = client.post(endpoint, headers=old_headers, json=original).json()
        new = client.post(endpoint, headers=mq_headers, json=mq).json()
        assert old["accepted"] and new["accepted"] and len(enqueued) == 2
        poisoned = {
            **mq,
            "job_id": "http-fixture",
            "callback": {"method": "POST", "url": "http://127.0.0.1:18766/result/http-fixture"},
        }
        assert not client.post(endpoint, headers=mq_headers, json=poisoned).json()["accepted"]
        assert client.get(f"{endpoint}/mq-fixture", headers=old_headers).status_code == 404
        assert client.get(f"{endpoint}/http-fixture", headers=mq_headers).status_code == 404
        result = client.get(f"{endpoint}/mq-fixture", headers=mq_headers).json()
        assert result["dataset_id"] == 104 and result["quality"] == "balanced"
        result = client.get(f"{endpoint}/http-fixture", headers=old_headers).json()
        assert result["dataset_id"] == 104 and result["quality"] == "fast"
        cancel = {"job_id": "mq-fixture", "dataset_id": 104, "reason": "test scope"}
        assert (
            client.post(
                f"{endpoint}/mq-fixture/cancel", headers=old_headers, json=cancel
            ).status_code
            == 404
        )
        assert (
            client.get("/v1/3dgs/datasets/104/recapture-source", headers=mq_headers).status_code
            == 401
        )
        with service.state.session_factory() as session:
            rows = session.scalars(select(ExternalJob)).all()
            assert {row.dataset_id for row in rows} == {"104", "4dlabs:104"}
            assert {row.owner for row in session.scalars(select(Job)).all()} == {
                "platform:104",
                "platform:4dlabs:104",
            }
            assert {row.owner for row in session.scalars(select(Upload)).all()} == {
                "platform:104",
                "platform:4dlabs:104",
            }


@pytest.mark.parametrize("initial, expected", [("queued", "cancelled"), ("running", "cancel_requested")])
def test_mq_cancel_only_touches_exact_4dlabs_job(tmp_path, sample_video, initial, expected, monkeypatch):
    from gsplat_service.celery_app import celery_app

    revoked = []
    monkeypatch.setattr(celery_app.control, "revoke", lambda task, *, terminate: revoked.append(task))
    _, settings, _ = make_service(tmp_path)
    token = "fixture-remoting-backend-authentication"
    settings.mq_bridge_api_token = type(settings.mq_bridge_api_token)(token)
    service = create_app(settings, enqueue_job=lambda job_id: job_id)
    legacy_headers = {"Authorization": f"Bearer {TOKEN}"}
    mq_headers = {"Authorization": f"Bearer {token}"}
    legacy = external_request(sample_video, job_id="legacy")
    with TestClient(service) as client:
        old = client.post("/v1/3dgs/jobs", headers=legacy_headers, json=legacy).json()

        def admit(key):
            body = {**legacy, "job_id": key, "result_transport": "rocketmq",
                    "callback": {"method": "POST", "url": f"http://127.0.0.1:18766/result/{key}"}}
            receipt = client.post("/v1/3dgs/jobs", headers=mq_headers, json=body).json()
            assert receipt["accepted"]
            return receipt["external_job_id"]

        target = admit("cancel-this")
        peer = admit("keep-this")
        with service.state.session_factory() as session:
            for job in (target, peer):
                session.get(Job, job).status = initial
            session.commit()
        root = "/v1/3dgs/mq-cancellations/"
        assert client.post(root + "cancel-this", headers=legacy_headers).status_code == 401
        assert client.post(root + "legacy", headers=mq_headers).status_code == 404
        assert client.post(root + target, headers=mq_headers).status_code == 404
        for _ in range(2):
            receipt = client.post(root + "cancel-this", headers=mq_headers)
            assert receipt.status_code == 200
            assert receipt.json()["status"] == expected
            assert receipt.json()["external_job_id"] == target
        with service.state.session_factory() as session:
            assert session.get(Job, target).cancel_requested
            assert session.get(ExternalJob, "cancel-this").request_json is None
            assert not session.get(Job, peer).cancel_requested
            assert not session.get(Job, old["external_job_id"]).cancel_requested
        assert revoked == ([target] if initial == "queued" else [])
