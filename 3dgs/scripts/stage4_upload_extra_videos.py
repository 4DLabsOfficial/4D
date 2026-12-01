"""Upload explicitly staged historical test MP4s via production TUS, no jobs yet."""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
from urllib.parse import urljoin

import httpx
from gsplat_service.config import Settings
from gsplat_service.database import create_database_engine, create_session_factory
from gsplat_service.media import sha256_file
from gsplat_service.models import Upload
from gsplat_service.stage4_process import write_json
from sqlalchemy import select


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    args = parser.parse_args()
    directory = args.directory.resolve()
    if not directory.is_relative_to(Path("/data/axzt/3dgs_experiments")) or directory.name != "local_videos":
        raise SystemExit("only explicitly staged benchmark source videos are accepted")
    settings = Settings(_env_file=[
        "/data/axzt/3dgs_app/config/service.env",
        "/data/axzt/3dgs_app/config/public-ingress.env",
    ])
    factory = create_session_factory(create_database_engine(settings))
    corpus = json.loads(args.corpus.read_text())
    seen = {source["sha256"] for source in corpus["sources"]}
    with httpx.Client(trust_env=False, timeout=300) as client:
        base = settings.public_base_url.rstrip("/")
        login = client.post(base + "/api/v1/auth/token", json={
            "username": settings.admin_username, "password": settings.admin_password,
        })
        login.raise_for_status()
        client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        for source in sorted(directory.glob("*.mp4")):
            digest = sha256_file(source)
            if digest in seen:
                continue
            # Read-only recovery of a previous completed upload; never write DB job state.
            with factory() as session:
                existing = session.scalar(select(Upload).where(
                    Upload.actual_sha256 == digest, Upload.status == "ready",
                    Upload.owner == settings.admin_username,
                ))
                upload_id = existing.id if existing else None
            if upload_id is None:
                response = client.post(base + "/api/v1/uploads", json={
                    "filename": source.name, "size_bytes": source.stat().st_size,
                    "sha256": digest, "content_type": "video/mp4",
                })
                response.raise_for_status()
                upload = response.json()
                upload_id = upload["id"]
                metadata = ",".join(f"{k} {base64.b64encode(v.encode()).decode()}"
                                    for k, v in upload["tus_metadata"].items())
                endpoint = upload["tus_endpoint"]
                response = client.post(endpoint, headers={
                    "Tus-Resumable": "1.0.0", "Upload-Length": str(source.stat().st_size),
                    "Upload-Metadata": metadata,
                })
                response.raise_for_status()
                location = urljoin(endpoint, response.headers["location"])
                with source.open("rb") as stream:
                    offset = 0
                    while block := stream.read(4 * 1024 * 1024):
                        response = client.patch(location, content=block, headers={
                            "Tus-Resumable": "1.0.0", "Upload-Offset": str(offset),
                            "Content-Type": "application/offset+octet-stream",
                        })
                        response.raise_for_status()
                        offset = int(response.headers["upload-offset"])
                response = client.post(base + f"/api/v1/uploads/{upload_id}/complete")
                response.raise_for_status()
                if response.json()["sha256"] != digest:
                    raise RuntimeError("uploaded source checksum mismatch")
            corpus["sources"].append({
                "kind": "video", "upload_id": upload_id, "sha256": digest,
                "source": str(source), "bytes": source.stat().st_size, "name": source.name,
            })
            seen.add(digest)
            write_json(args.corpus, corpus)
            print(json.dumps({"name": source.name, "upload_id": upload_id, "job_submitted": False}), flush=True)


if __name__ == "__main__":
    main()
