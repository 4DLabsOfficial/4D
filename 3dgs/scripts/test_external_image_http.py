#!/usr/bin/env python3
"""Isolated real-HTTP ZIP/callback smoke; native training uses labelled fixtures.

No production DB, platform account, cloud objects or GPU are touched. Run with
PYTHONPATH=services/backend/src using the API's Python environment.
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import threading
import zipfile
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient
from gsplat_service.api import create_app
from gsplat_service.config import Settings
from gsplat_service.image_datasets import MIN_NEW_RECONSTRUCTION_PHOTOS
from gsplat_service.models import ExternalJob
from gsplat_service.ooosplat_experiment import OOOSplatPreset
from gsplat_service.pipeline import PipelineRunner
from PIL import Image


def main():
    photo = io.BytesIO()
    Image.new("RGBA", (32, 24), (20, 40, 60, 128)).save(photo, "PNG")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        for index in range(1, MIN_NEW_RECONSTRUCTION_PHOTOS + 1):
            bundle.writestr(f"images/{index:06d}.png", photo.getvalue())
    payload = archive.getvalue()
    received, callbacks, declarations = {}, [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            assert self.path == "/photos.zip?signature=protocol-smoke"
            assert self.headers["X-Test-Source"] == "zip"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_PUT(self):
            received[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
            self.respond({"accepted": True})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/upload-urls":
                declarations.append(body)
                self.respond(
                    {
                        "accepted": True,
                        "job_id": body["job_id"],
                        "files": [
                            dict(
                                item,
                                object_key="smoke/" + item["relative_path"],
                                method="PUT",
                                url=base + "/outputs/" + item["role"],
                                headers={},
                            )
                            for item in body["outputs"]
                        ],
                    }
                )
            elif self.path == "/callback":
                callbacks.append(body)
                self.respond({"accepted": True})
            else:
                self.send_error(404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(
            prefix="external-image-protocol-"
        ) as temporary:
            root = Path(temporary)
            script = root / "fixture-pipeline.sh"
            script.touch()
            settings = Settings(
                environment="test",
                data_root=root / "runtime",
                database_url=f"sqlite:///{root / 'service.db'}",
                external_integration_enabled=True,
                external_api_token="isolated-protocol-smoke-token-0123456789",
                admin_password="isolated-smoke-only",
                worldmirror_pipeline_script=script,
                external_callback_attempts=1,
            )
            queue = []
            app = create_app(settings, enqueue_job=lambda job: queue.append(job) or job)
            body = dict(
                job_id="isolated_image_zip_smoke",
                dataset_id=202,
                dataset_name="Protocol smoke",
                source_type="three_dgs",
                source_format="image_zip",
                expires_at=(
                    datetime.now(timezone.utc) + timedelta(hours=1)
                ).isoformat(),
                input={
                    "type": "presigned_get_files",
                    "files": [
                        {
                            "role": "source_images_archive",
                            "relative_path": "source/photos.zip",
                            "object_key": "test/photos.zip",
                            "url": base + "/photos.zip?signature=protocol-smoke",
                            "method": "GET",
                            "headers": {"X-Test-Source": "zip"},
                            "content_type": "application/zip",
                            "file_size": len(payload),
                            "content_md5": hashlib.md5(payload).hexdigest(),
                            "required": True,
                        }
                    ],
                },
                upload={"url": base + "/upload-urls", "method": "POST", "headers": {}},
                callback={"url": base + "/callback", "method": "POST", "headers": {}},
            )
            with TestClient(app) as client:
                accepted = client.post(
                    "/v1/3dgs/jobs",
                    json=body,
                    headers={
                        "Authorization": "Bearer isolated-protocol-smoke-token-0123456789",
                    },
                )
                assert accepted.status_code == 200 and accepted.json()["accepted"], (
                    accepted.text
                )
                job_id = accepted.json()["external_job_id"]
                assert queue == [job_id]
                runner = PipelineRunner(
                    settings,
                    app.state.session_factory,
                    preset_override=OOOSplatPreset.for_job("reconstruction"),
                )

                def fixture_pipeline(job, command, environment, log_path, iterations):
                    source, project = Path(command[2]), Path(command[3])
                    assert source.is_dir()
                    assert len(list(source.glob("*.png"))) == MIN_NEW_RECONSTRUCTION_PHOTOS
                    assert (
                        iterations == 15000
                        and environment["OOOSPLAT_QUALITY"] == "balanced"
                    )
                    assert (source / "000001.png").read_bytes() == photo.getvalue()
                    (project / "results").mkdir()
                    (project / "results/model.ply").write_bytes(
                        b"PROTOCOL FIXTURE, NOT A MODEL"
                    )
                    (project / "results/trajectory_color.mp4").write_bytes(
                        b"PROTOCOL FIXTURE, NOT A VIDEO"
                    )
                    (project / "summary.json").write_text("{}")

                runner._run_pipeline_process = fixture_pipeline
                runner._run_sog_conversion = lambda job, model, sog: sog.write_bytes(
                    b"PROTOCOL FIXTURE"
                )
                assert runner.run(job_id)["status"] == "completed"
                assert len(declarations) == len(callbacks) == 1
                assert (
                    callbacks[0]["status"] == "success"
                    and len(callbacks[0]["outputs"]) == 3
                )
                assert {item["relative_path"] for item in callbacks[0]["outputs"]} == {
                    "3dgs/model.ply",
                    "3dgs/model.sog",
                    "3dgs/model.mp4",
                }
                for item in callbacks[0]["outputs"]:
                    actual = received["/outputs/" + item["role"]]
                    assert len(actual) == item["file_size"]
                    assert hashlib.md5(actual).hexdigest() == item["content_md5"]
                assert not (settings.jobs_dir / job_id).exists()
                with app.state.session_factory() as session:
                    record = session.get(ExternalJob, body["job_id"])
                    assert (
                        record.callback_status == "success"
                        and record.request_json is None
                    )
        print(
            json.dumps(
                {
                    "passed": True,
                    "real_http_download_put_callback": True,
                    "native_training": "fixture only",
                    "production_jobs_created": 0,
                    "gpus_used": [],
                }
            )
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    main()
