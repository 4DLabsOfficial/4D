"""Re-test unchanged full sources through App upload/job/download APIs."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import time
from pathlib import Path
from urllib.parse import urljoin

import httpx
from gsplat_service.config import Settings
from gsplat_service.ooosplat_experiment import ENV_FILES
from gsplat_service.stage4_process import write_json


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--api",
        choices=("http://127.0.0.1:8772", "http://127.0.0.1:8080/gsplat"),
        required=True,
    )
    parser.add_argument(
        "--case",
        action="append",
        required=True,
        help="name|video-path-or-images-relative-path|baseline-job-id",
    )
    parser.add_argument("--submit-only", action="store_true")
    parser.add_argument(
        "--retry-job",
        help="reuse the verified upload via the normal API retry route; one case only",
    )
    args = parser.parse_args()
    if args.retry_job and len(args.case) != 1:
        raise ValueError("retry requires exactly one case")
    settings = Settings(_env_file=ENV_FILES)
    args.output.mkdir(parents=True, exist_ok=True)
    public = "http://127.0.0.1:8080/gsplat"
    ledgers = []
    with httpx.Client(trust_env=False, timeout=180) as client:

        def login():
            response = client.post(
                args.api + "/api/v1/auth/token",
                json={
                    "username": settings.admin_username,
                    "password": settings.admin_password,
                },
            )
            response.raise_for_status()
            client.headers["Authorization"] = (
                "Bearer " + response.json()["access_token"]
            )

        def call(method, base, path, **kwargs):
            response = client.request(method, base + path, **kwargs)
            if method == "GET" and response.status_code == 401:
                login()
                response = client.request(method, base + path, **kwargs)
            response.raise_for_status()
            return response.json()

        login()
        call("GET", args.api, "/api/v1/health/ready")
        for case in args.case:
            name, source, baseline = case.split("|", 2)
            if Path(name).name != name or name in {".", ".."}:
                raise ValueError("unsafe case name")
            folder = args.output / name
            folder.mkdir(exist_ok=True)
            audit = folder / "api-audit.json"
            ledger = json.loads(audit.read_text()) if audit.exists() else None
            if ledger is not None and not ledger.get("job_id"):
                raise RuntimeError(
                    "uncertain prior POST; reconcile existing audit before resubmitting"
                )
            if ledger is None:
                ledger = {
                    "name": name,
                    "source": source,
                    "baseline_job_id": baseline,
                    "api": args.api,
                    "public_api": settings.public_base_url,
                    "variant": "ooosplat",
                    "state": "reserving",
                }
                write_json(audit, ledger)
                reference = call("GET", public, "/api/v1/jobs/" + baseline)
                write_json(folder / "baseline-job.json", reference)
                if args.retry_job:
                    failed = call("GET", public, "/api/v1/jobs/" + args.retry_job)
                    verified = call(
                        "GET", public, "/api/v1/uploads/" + failed["upload_id"]
                    )
                    ledger.update(
                        upload_id=verified["id"],
                        sha256=verified["sha256"],
                        size_bytes=verified["size_bytes"],
                        retry_of=args.retry_job,
                        state="retrying",
                    )
                    write_json(audit, ledger)
                    job = call("POST", args.api, f"/api/v1/jobs/{args.retry_job}/retry")
                    ledger.update(job_id=job["id"], state="submitted")
                    write_json(audit, ledger)
                    ledgers.append(ledger)
                    print(
                        json.dumps(
                            {"name": name, "job_id": job["id"], "app_visible": True}
                        ),
                        flush=True,
                    )
                    continue
                if name == "raspberry90":
                    upload = call(
                        "POST",
                        args.api,
                        "/api/v1/admin/image-datasets",
                        json={"relative_path": source, "name": "OOOSplat-raspberry90"},
                    )
                    if upload["probe"]["image_count"] != 90:
                        raise RuntimeError("expected all 90 original images")
                    ledger.update(
                        input_kind="images",
                        sha256=upload["sha256"],
                        size_bytes=upload["size_bytes"],
                        image_count=90,
                    )
                else:
                    filename = Path(source).resolve(strict=True)
                    sha = digest(filename)
                    prior = call(
                        "GET", public, "/api/v1/uploads/" + reference["upload_id"]
                    )
                    if prior["sha256"] != sha:
                        raise RuntimeError("baseline and experiment source differ")
                    ledger.update(
                        input_kind="video",
                        sha256=sha,
                        size_bytes=filename.stat().st_size,
                    )
                    upload = call(
                        "POST",
                        args.api,
                        "/api/v1/uploads",
                        json={
                            "filename": f"OOOSplat-{name}.mp4",
                            "size_bytes": filename.stat().st_size,
                            "content_type": "video/mp4",
                            "sha256": sha,
                        },
                    )
                    ledger.update(upload_id=upload["id"], state="uploading")
                    write_json(audit, ledger)
                    endpoint = "http://127.0.0.1:8080/uploads/files/"
                    metadata = ",".join(
                        k + " " + base64.b64encode(v.encode()).decode()
                        for k, v in upload["tus_metadata"].items()
                    )
                    response = client.post(
                        endpoint,
                        headers={
                            "Tus-Resumable": "1.0.0",
                            "Upload-Length": str(filename.stat().st_size),
                            "Upload-Metadata": metadata,
                        },
                    )
                    response.raise_for_status()
                    location = urljoin(endpoint, response.headers["Location"])
                    if not location.startswith(endpoint):
                        raise RuntimeError("unexpected TUS target")
                    offset = 0
                    with filename.open("rb") as file:
                        for chunk in iter(lambda: file.read(4 * 1024 * 1024), b""):
                            response = client.patch(
                                location,
                                content=chunk,
                                headers={
                                    "Tus-Resumable": "1.0.0",
                                    "Upload-Offset": str(offset),
                                    "Content-Type": "application/offset+octet-stream",
                                },
                            )
                            response.raise_for_status()
                            offset = int(response.headers["Upload-Offset"])
                    verified = call(
                        "POST", args.api, f"/api/v1/uploads/{upload['id']}/complete"
                    )
                    if verified["status"] != "ready" or verified["sha256"] != sha:
                        raise RuntimeError("TUS upload integrity check failed")
                ledger.update(upload_id=upload["id"], state="submitting")
                write_json(audit, ledger)
                job = call(
                    "POST", args.api, "/api/v1/jobs", json={"upload_id": upload["id"]}
                )
                ledger.update(job_id=job["id"], state="submitted")
                write_json(audit, ledger)
                visible = call("GET", public, "/api/v1/jobs/" + job["id"])
                write_json(folder / "job-status.json", visible)
                print(
                    json.dumps(
                        {"name": name, "job_id": job["id"], "app_visible": True}
                    ),
                    flush=True,
                )
            ledgers.append(ledger)
        if args.submit_only:
            return
        while True:
            rows = []
            for ledger in ledgers:
                folder = args.output / ledger["name"]
                job = call("GET", public, "/api/v1/jobs/" + ledger["job_id"])
                write_json(folder / "job-status.json", job)
                rows.append(
                    {
                        "name": ledger["name"],
                        **{
                            key: job.get(key)
                            for key in (
                                "id",
                                "status",
                                "stage",
                                "progress",
                                "error_message",
                                "timing",
                                "result_summary",
                            )
                        },
                    }
                )
                if (
                    job["status"] == "completed"
                    and not (folder / "downloaded.json").exists()
                ):
                    fetcher = (
                        settings.data_root
                        / "api-tests/20261003_aerial_wechat/api_client.py"
                    )
                    subprocess.run(
                        [
                            "/data/axzt/conda_envs/gsplat-service/bin/python",
                            str(fetcher),
                            "fetch",
                            "--audit",
                            str(folder / "api-audit.json"),
                            "--api",
                            public,
                        ],
                        check=True,
                    )
                    write_json(
                        folder / "downloaded.json",
                        {"job_id": job["id"], "at": time.time()},
                    )
            write_json(args.output / "status.json", {"at": time.time(), "jobs": rows})
            print(json.dumps(rows, ensure_ascii=False), flush=True)
            if all(
                row["status"] in {"completed", "failed", "cancelled"} for row in rows
            ):
                write_json(
                    args.output / "finished.json", {"at": time.time(), "jobs": rows}
                )
                return
            time.sleep(20)


if __name__ == "__main__":
    main()
