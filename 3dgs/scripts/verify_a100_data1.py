"""Post-migration checks, including one tiny TUS upload; never starts training.

Run with the service Python as developer. Credentials are read in memory from the
running API environment, not printed or copied into the report.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
from sqlalchemy import create_engine, text


def runtime_environment(unit: str) -> dict[str, str]:
    pid = int(subprocess.check_output(
        ["systemctl", "show", unit, "-p", "MainPID", "--value"], text=True,
    ).strip())
    if pid <= 0:
        raise RuntimeError(f"{unit} is not running")
    return dict(item.decode().split("=", 1)
                for item in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                if b"=" in item)


def main() -> None:
    env = runtime_environment("gsplat-api.service")
    worker_env = runtime_environment("gsplat-stage4-worker.service")
    root = Path("/data1/3dgs/3dgs_app")
    for current in (env, worker_env):
        assert current["GSPLAT_DATA_ROOT"] == str(root)
        assert current["GSPLAT_RECONSTRUCTION_VARIANT"] == "stage5"
        assert current["GSPLAT_SCENE_CACHE_ROOT"].startswith("/data1/3dgs/")
        assert current["GSPLAT_WORLDMIRROR_MODEL_ROOT"].startswith("/data1/3dgs/")
    assert Path("/data/3dgs/3dgs_app").is_symlink()
    assert Path("/data/3dgs/3dgs_app").resolve() == root
    assert root.stat().st_dev == Path("/data1").stat().st_dev
    assert root.stat().st_dev != Path("/data").stat().st_dev
    assert Path(env["GSPLAT_MOBILE_WEB_DIR"]).resolve().is_relative_to(root)
    engine = create_engine(env["GSPLAT_DATABASE_URL"])
    report: dict = {"data_root": str(root), "variant": "stage5"}
    container_storage = {}
    for name, destination in (
        ("gsplat-postgres", "/var/lib/postgresql/data"),
        ("gsplat-redis", "/data"),
    ):
        pid = subprocess.check_output([
            "sudo", "-n", "docker", "inspect", "--format", "{{.State.Pid}}", name,
        ], text=True).strip()
        mounts = subprocess.check_output([
            "sudo", "-n", "cat", f"/proc/{pid}/mountinfo",
        ], text=True)
        matches = [line.split() for line in mounts.splitlines()
                   if line.split()[4] == destination]
        assert len(matches) == 1
        expected_device = f"{os.major(root.stat().st_dev)}:{os.minor(root.stat().st_dev)}"
        assert matches[0][2] == expected_device
        container_storage[name] = {"mount": destination, "on_data1": True}
    report["database_container_storage"] = container_storage
    with engine.connect() as db:
        report["job_status_counts"] = dict(db.execute(text(
            "SELECT status,count(*) FROM jobs GROUP BY status"
        )).all())
        # Prefer a recent completed job owned by the login account.
        artifacts = db.execute(text(
            "WITH latest AS (SELECT j.id FROM jobs j WHERE j.owner=:owner "
            "AND j.status='completed' AND (SELECT count(*) FROM artifacts a "
            "WHERE a.job_id=j.id AND a.kind IN ('source_ply','mobile_sog','preview_video'))=3 "
            "ORDER BY j.created_at DESC LIMIT 1) "
            "SELECT a.id,a.kind,a.path,a.sha256 FROM artifacts a JOIN latest j ON j.id=a.job_id "
            "WHERE a.kind IN ('source_ply','mobile_sog','preview_video') ORDER BY a.kind"
        ), {"owner": env["GSPLAT_ADMIN_USERNAME"]}).mappings().all()
    assert {a["kind"] for a in artifacts} == {"source_ply", "mobile_sog", "preview_video"}
    for artifact in artifacts:
        path = Path(artifact["path"]).resolve()
        assert path.is_relative_to(root / "jobs") and path.is_file()
        assert path.stat().st_dev == root.stat().st_dev
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest() if sys.version_info >= (3, 11) else None
            if digest is None:
                sha = hashlib.sha256()
                for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                    sha.update(chunk)
                digest = sha.hexdigest()
        assert digest == artifact["sha256"]
    report["verified_existing_artifacts"] = [a["kind"] for a in artifacts]

    with httpx.Client(base_url="http://127.0.0.1:8765", trust_env=False, timeout=30) as client:
        ready = client.get("/api/v1/health/ready")
        ready.raise_for_status()
        report["health"] = ready.json()
        login = client.post("/api/v1/auth/token", json={
            "username": env["GSPLAT_ADMIN_USERNAME"],
            "password": env["GSPLAT_ADMIN_PASSWORD"],
        })
        login.raise_for_status()
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        listed = client.get("/api/v1/admin/jobs", headers=headers)
        listed.raise_for_status()
        report["admin_visible_jobs"] = len(listed.json())
        ranges = {}
        for artifact in artifacts:
            result = client.get(f"/api/v1/artifacts/{artifact['id']}/download",
                                headers=headers | {"Range": "bytes=0-1023"})
            assert result.status_code == 206 and 0 < len(result.content) <= 1024
            ranges[artifact["kind"]] = result.status_code
        report["existing_artifact_range_status"] = ranges
        public_root = env["GSPLAT_PUBLIC_BASE_URL"].rstrip("/")
        public_ready = client.get(public_root + "/api/v1/health/ready")
        public_ready.raise_for_status()
        report["public_health"] = public_ready.json()
        public_ranges = {}
        for artifact in artifacts:
            access = client.post(public_root + f"/api/v1/artifacts/{artifact['id']}/access",
                                 headers=headers)
            access.raise_for_status()
            result = client.get(access.json()["url"], headers={"Range": "bytes=0-1023"})
            assert result.status_code == 206 and len(result.content) == 1024
            public_ranges[artifact["kind"]] = result.status_code
        report["public_artifact_range_status"] = public_ranges

        # Generate a small valid video and test admission, TUS PATCH and final
        # validation only. Do not create a reconstruction job or use any GPU.
        (root / "tmp").mkdir(mode=0o750, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="data1-upload-check-", dir=root / "tmp") as tmp:
            video = Path(tmp) / "migration-check.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                "testsrc=size=64x96:rate=4:duration=1", "-pix_fmt", "yuv420p", str(video),
            ], check=True)
            payload = video.read_bytes()
            reservation = client.post("/api/v1/uploads", headers=headers, json={
                "filename": video.name, "size_bytes": len(payload),
                "content_type": "video/mp4", "sha256": hashlib.sha256(payload).hexdigest(),
            })
            reservation.raise_for_status()
            upload_id = reservation.json()["id"]
            with httpx.Client(base_url="http://127.0.0.1:1080", trust_env=False, timeout=30) as tus:
                tus_headers = headers | {"Tus-Resumable": "1.0.0"}
                created = tus.post("/uploads/files/", headers=tus_headers | {
                    "Upload-Length": str(len(payload)),
                    "Upload-Metadata": "uploadId " + base64.b64encode(upload_id.encode()).decode(),
                })
                created.raise_for_status()
                location = created.headers["Location"]
                from urllib.parse import urlsplit
                upload_path = urlsplit(location).path
                transferred = tus.patch(upload_path, headers=tus_headers | {
                    "Content-Type": "application/offset+octet-stream", "Upload-Offset": "0",
                }, content=payload)
                transferred.raise_for_status()
                completed = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=headers)
                completed.raise_for_status()
                path = Path(completed.json()["storage_path"]) if "storage_path" in completed.json() else root / "uploads" / upload_id
                assert path.is_file() and path.resolve().is_relative_to(root / "uploads")
                assert path.stat().st_dev == Path("/data1").stat().st_dev
                assert path.read_bytes() == payload
                report["new_tus_upload"] = {"size_bytes": len(payload), "stored_on_data1": True}
                deleted = tus.delete(upload_path, headers=tus_headers)
                deleted.raise_for_status()
            # Remove only the synthetic reservation, with no reconstruction job.
            with engine.begin() as db:
                assert db.execute(text("SELECT count(*) FROM jobs WHERE upload_id=:id"),
                                  {"id": upload_id}).scalar_one() == 0
                db.execute(text("DELETE FROM uploads WHERE id=:id"), {"id": upload_id})
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
