import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from test_external_protocol import TOKEN, external_request, make_service

from gsplat_service.models import Job, PlatformQualitySelection, Upload
from gsplat_service.ooosplat_experiment import OOOSplatPreset
from gsplat_service.ooosplat_quality import ITERATIONS, preset_quality, quality_preset
from gsplat_service.schemas import JobCreate


@pytest.mark.parametrize("quality,steps", [("fast", 8000), ("balanced", 15000), ("high", 30000)])
def test_official_choice_is_pinned_and_retries_preserve_it(service, auth_headers, quality, steps):
    client, _, _ = service
    with client.app.state.session_factory() as session:
        session.add(
            Upload(
                id="a" * 32,
                owner="researcher",
                filename="video.mp4",
                extension=".mp4",
                content_type="video/mp4",
                size_bytes=100,
                received_bytes=100,
                status="ready",
            )
        )
        session.commit()
    response = client.post(
        "/api/v1/jobs", headers=auth_headers, json={"upload_id": "a" * 32, "quality": quality}
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["quality"] == quality
    assert job["preset"] == quality_preset(quality)
    preset = OOOSplatPreset.for_job(job["preset"])
    assert preset.iterations == steps and preset.quality == quality
    assert preset.algorithm.endswith(quality) and not preset.requires_checkpoint
    with client.app.state.session_factory() as session:
        session.get(Job, job["id"]).status = "failed"
        session.commit()
    retried = client.post(f"/api/v1/jobs/{job['id']}/retry", headers=auth_headers)
    assert retried.status_code == 202
    assert retried.json()["preset"] == job["preset"]


def test_old_requests_and_jobs_stay_balanced():
    assert JobCreate(upload_id="a" * 32, preset="high").quality == "balanced"
    for old in ("reconstruction", "high", "standard", "preview"):
        assert preset_quality(old) == "balanced"
    with pytest.raises(ValueError):
        JobCreate(upload_id="a" * 32, quality="maximum")


@pytest.mark.parametrize("quality", ["fast", "balanced", "high"])
def test_direct_platform_api_quality_and_duplicate_are_immutable(tmp_path, sample_video, quality):
    client, _, queued = make_service(tmp_path)
    with client:
        body = external_request(sample_video)
        body["algorithm"]["quality"] = quality
        headers = {"Authorization": f"Bearer {TOKEN}"}
        first = client.post("/v1/3dgs/jobs", headers=headers, json=body).json()
        assert first["accepted"]
        body["algorithm"]["quality"] = "high" if quality != "high" else "fast"
        again = client.post("/v1/3dgs/jobs", headers=headers, json=body).json()
        assert again["external_job_id"] == first["external_job_id"] and len(queued) == 1
        with client.app.state.session_factory() as session:
            assert session.get(Job, first["external_job_id"]).preset == quality_preset(quality)


@pytest.mark.parametrize("quality", ["fast", "balanced", "high"])
def test_cloud_app_reserves_mode_before_single_platform_dispatch(
    tmp_path, sample_video, monkeypatch, quality
):
    client, _, queued = make_service(tmp_path)
    requests = []

    class Platform:
        def __init__(self, **kwargs):
            assert kwargs["trust_env"] is False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, url, headers):
            requests.append(url)
            assert headers["Authorization"] == "Bearer platform-user-token"
            return httpx.Response(200, json={"data": {"id": 104, "source_type": "three_dgs"}})

    # Only patch the platform HTTP client after TestClient construction.
    monkeypatch.setattr("gsplat_service.api.httpx.Client", Platform)
    with client:
        endpoint = "/api/v1/platform/datasets/104/quality"
        assert client.post(endpoint, json={"quality": quality}).status_code == 401
        selected = client.post(
            endpoint,
            headers={"Authorization": "Bearer platform-user-token"},
            json={"quality": quality},
        )
        assert selected.status_code == 200 and selected.json()["quality"] == quality
        assert not queued  # reserving never starts or duplicates the algorithm
        accepted = client.post(
            "/v1/3dgs/jobs",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json=external_request(sample_video),
        ).json()
        assert accepted["accepted"] and len(queued) == 1
        with client.app.state.session_factory() as session:
            assert session.get(Job, accepted["external_job_id"]).preset == quality_preset(quality)
            selected = session.get(PlatformQualitySelection, "104")
            assert selected.quality == quality
            assert "token" not in selected.__dict__
        same = client.post(
            endpoint,
            headers={"Authorization": "Bearer platform-user-token"},
            json={"quality": quality},
        )
        assert same.status_code == 200
        different = "high" if quality != "high" else "fast"
        assert (
            client.post(
                endpoint,
                headers={"Authorization": "Bearer platform-user-token"},
                json={"quality": different},
            ).status_code
            == 409
        )
        assert len(queued) == 1
        assert requests == ["http://platform.test/api/datasets/104"] * 3


@pytest.mark.parametrize("quality", ["fast", "high"])
def test_official_cli_receives_quality_without_custom_hyperparameters(
    tmp_path, monkeypatch, quality
):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "quality_pipeline_test", scripts / "ooosplat_pipeline.py"
    )
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    source, job = tmp_path / "video.mp4", tmp_path / "job"
    source.touch()
    job.mkdir()
    monkeypatch.setenv("GPU", "2")
    monkeypatch.setenv("OOOSPLAT_QUALITY", quality)
    monkeypatch.setattr(pipeline.sys, "argv", ["pipeline", str(source), str(job)])
    monkeypatch.setattr(pipeline.subprocess, "check_output", lambda *a, **kw: pipeline.UPSTREAM)
    monkeypatch.setattr(pipeline, "verify_colmap", lambda c: c)
    monkeypatch.setattr(pipeline, "verify_geometry_runtime", lambda *a: {"unit_test": True})
    monkeypatch.setattr(pipeline, "colmap_configuration", lambda c: {"backend": "ooosplat-060"})
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: "/usr/bin/" + name)
    calls = []

    def capture(command, **kwargs):
        calls.append(command)
        raise RuntimeError("capture")

    monkeypatch.setattr(pipeline.subprocess, "Popen", capture)
    with pytest.raises(RuntimeError, match="capture"):
        pipeline.main()
    assert calls[0][-2:] == ["--quality", quality]
    assert "--iterations" not in calls[0] and "--max-resolution" not in calls[0]
    assert json.loads((job / "ooosplat-command.json").read_text())["quality"] == quality
    config = json.loads((scripts.parent / "third_party/ooosplat/config/pipeline-optimization.json").read_text())
    profile = config["qualities"][quality]["automaticOptimizationOn"]["initialBrushProfile"]
    assert config["brushProfiles"][profile]["totalSteps"] == ITERATIONS[quality]
