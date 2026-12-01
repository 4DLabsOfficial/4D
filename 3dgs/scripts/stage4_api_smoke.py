"""Real MP4 + photo ZIP through isolated HTTP/TUS API. Does not mock algorithms."""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import time
import zipfile
from pathlib import Path
from urllib.parse import urljoin

import httpx
from gsplat_service.config import Settings
from gsplat_service.media import sha256_file
from gsplat_service.stage4_process import write_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--video", type=Path)
    parser.add_argument("--images", type=Path)
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    settings = Settings(_env_file=root / "config/service.env")
    if settings.data_root.resolve() != root or not settings.stage4_enabled:
        raise SystemExit("not a stage4 validation configuration")
    audit = root / "api-smoke.json"
    with httpx.Client(base_url=settings.public_base_url, trust_env=False, timeout=300) as client:
        response = client.post("/api/v1/auth/token", json={
            "username": settings.admin_username, "password": settings.admin_password,
        })
        response.raise_for_status()
        client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
        if args.status:
            for job in json.loads(audit.read_text())["jobs"]:
                result = client.get(f"/api/v1/jobs/{job['job_id']}")
                result.raise_for_status()
                body = result.json()
                print(json.dumps({key: body.get(key) for key in
                                  ("id", "status", "stage", "progress", "error_message",
                                   "result_summary", "artifacts")}, ensure_ascii=False))
            return
        if audit.exists():
            raise SystemExit("smoke submissions already exist; inspect --status instead")
        tus_name = "gsplat-stage4-validation-tusd"
        active = subprocess.run(["systemctl", "--user", "is-active", tus_name], capture_output=True, check=False)
        if active.returncode != 0:
            subprocess.run([
                "systemd-run", "--user", f"--unit={tus_name}", "--service-type=exec",
                "--property=Restart=on-failure", "--property=RestartSec=3", "--property=UMask=0077",
                "/data/axzt/tools/tusd/tusd", "-host", "127.0.0.1", "-port", "11080",
                "-base-path", "/uploads/files/", "-upload-dir", str(settings.upload_dir),
                "-max-size", str(settings.max_upload_bytes), "-disable-download",
                "-hooks-http", f"{settings.public_base_url}/internal/tus/hooks?secret={settings.hook_secret}",
                "-hooks-enabled-events", "pre-create,post-create,post-receive,post-finish,post-terminate",
            ], check=True, capture_output=True)
        files = []
        if args.video:
            files.append(("phone-video", args.video.resolve(), "stage4_phone_smoke.mp4"))
        if args.images:
            bundle = root / "smoke-train-images.zip"
            images = sorted(p for p in args.images.iterdir() if p.suffix.lower() in {".jpg", ".png", ".jpeg"})
            if len(images) < 2:
                raise SystemExit("image smoke needs at least two real images")
            with zipfile.ZipFile(bundle, "x", compression=zipfile.ZIP_STORED) as archive:
                for image in images:
                    archive.write(image, f"images/{image.name}")
            files.append(("train-photos", bundle, "stage4_train_images.zip"))
        results = {"jobs": []}
        write_json(audit, results)
        for kind, source, filename in files:
            start = time.monotonic()
            reserve = client.post("/api/v1/uploads", json={
                "filename": filename, "size_bytes": source.stat().st_size,
                "content_type": "application/zip" if filename.endswith(".zip") else "video/mp4",
                "sha256": sha256_file(source),
            })
            reserve.raise_for_status()
            upload = reserve.json()
            metadata = ",".join(
                f"{key} {base64.b64encode(value.encode()).decode()}"
                for key, value in upload["tus_metadata"].items()
            )
            endpoint = "http://127.0.0.1:11080/uploads/files/"
            created = client.post(endpoint, headers={
                "Tus-Resumable": "1.0.0", "Upload-Length": str(source.stat().st_size),
                "Upload-Metadata": metadata,
            })
            created.raise_for_status()
            location = urljoin(endpoint, created.headers["location"])
            offset = 0
            with source.open("rb") as stream:
                while chunk := stream.read(4 * 1024 * 1024):
                    patched = client.patch(location, content=chunk, headers={
                        "Tus-Resumable": "1.0.0", "Upload-Offset": str(offset),
                        "Content-Type": "application/offset+octet-stream",
                    })
                    patched.raise_for_status()
                    offset = int(patched.headers["upload-offset"])
            completed = client.post(f"/api/v1/uploads/{upload['id']}/complete")
            completed.raise_for_status()
            if completed.json()["sha256"] != sha256_file(source):
                raise RuntimeError("API upload SHA256 verification failed")
            job = client.post("/api/v1/jobs", json={"upload_id": upload["id"], "orientation": "auto"})
            job.raise_for_status()
            results["jobs"].append({
                "kind": kind, "source": str(source), "job_id": job.json()["id"],
                "upload_id": upload["id"], "upload_bytes": offset,
                "http_upload_and_verify_seconds": time.monotonic() - start,
            })
            write_json(audit, results)
            print(json.dumps(results["jobs"][-1], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
