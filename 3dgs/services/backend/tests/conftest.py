from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gsplat_service.api import create_app
from gsplat_service.config import Settings


@pytest.fixture
def sample_video(tmp_path: Path) -> Path:
    path = tmp_path / "sample.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=64x96:rate=4:duration=1",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture
def service(tmp_path: Path) -> Iterator[tuple[TestClient, Settings, list[str]]]:
    queued: list[str] = []
    mobile_web_dir = tmp_path / "mobile-web"
    mobile_web_dir.mkdir()
    (mobile_web_dir / "index.html").write_text("<!doctype html><title>Splat Capture</title>")
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'service.db'}",
        data_root=tmp_path / "runtime",
        mobile_web_dir=mobile_web_dir,
        jwt_secret="test-secret-with-enough-entropy-0123456789",
        admin_username="researcher",
        admin_password="correct-password",
        hook_secret="test-hook-secret",
        tus_public_url="http://testserver/uploads/files/",
        require_sog=False,
    )
    app = create_app(settings, enqueue_job=lambda job_id: queued.append(job_id) or f"task-{job_id}")
    with TestClient(app) as client:
        yield client, settings, queued


@pytest.fixture
def auth_headers(service: tuple[TestClient, Settings, list[str]]) -> dict[str, str]:
    client, _, _ = service
    response = client.post(
        "/api/v1/auth/token",
        json={"username": "researcher", "password": "correct-password"},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
