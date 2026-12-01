import json

from gsplat_service.models import Upload
from gsplat_service.stage4_plan import create_plan, plan_path


def ready_upload(client, settings):
    with client.app.state.session_factory() as session:
        upload = Upload(
            id="a" * 32,
            owner="researcher",
            filename="hq.mp4",
            extension=".mp4",
            content_type="video/mp4",
            size_bytes=100,
            status="ready",
            storage_path="/source.mp4",
            actual_sha256="b" * 64,
        )
        session.add(upload)
        session.commit()


def test_experiment_pinned_before_outbox_and_original_worker_honors_it(
    service, auth_headers, tmp_path
):
    client, settings, queued = service
    settings.stage4_enabled = True
    settings.reconstruction_variant = "stage5"
    settings.pin_pipeline_on_admission = True
    settings.scene_quality_profile = "ooosplat-hq"
    settings.scene_dense_refinement = "extended"
    script = tmp_path / "experimental/scripts/run_scene_hybrid_experiment.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/bash\nexit 0\n")
    settings.worldmirror_pipeline_script = script
    ready_upload(client, settings)
    response = client.post("/api/v1/jobs", headers=auth_headers, json={"upload_id": "a" * 32})
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    path = plan_path(settings, job_id)
    plan = json.loads(path.read_text())
    assert plan["script"] == str(script)
    assert plan["environment"]["DENSE_MAX_EDGE"] == "1920"
    assert plan["environment"]["WORLDMIRROR_MAX_FRAMES"] == "32"
    assert plan["environment"]["WORLDMIRROR_DENSE_REFINE_STOP"] == "5000"
    assert plan["environment"]["GPUS"] == "0,1,2,3"
    settings.worldmirror_pipeline_script = tmp_path / "old/not-even-resolved.sh"
    settings.scene_quality_profile = "stage5"
    # Production create_plan does not rewrite an already committed experiment.
    from gsplat_service.models import Job

    with client.app.state.session_factory() as session:
        assert (
            create_plan(settings, session.get(Job, job_id), session.get(Upload, "a" * 32)) == plan
        )
    assert not queued
    assert client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers).status_code == 200


def test_ordinary_stage5_admission_does_not_create_an_experimental_plan(service, auth_headers):
    client, settings, queued = service
    settings.stage4_enabled = True
    settings.reconstruction_variant = "stage5"
    ready_upload(client, settings)
    response = client.post("/api/v1/jobs", headers=auth_headers, json={"upload_id": "a" * 32})
    assert response.status_code == 202
    assert not plan_path(settings, response.json()["id"]).exists()
    assert not queued
