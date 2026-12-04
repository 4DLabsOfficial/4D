"""Durable full-video App-API tests of an admission-pinned experimental release.

Shares the existing App's API database and FIFO GPU coordinator. No direct
database jobs, manual GPU launches, secret output, or production reconfiguration.
"""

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
from gsplat_service.stage4_process import write_json

ENV_FILES = [
    "/data/3dgs/3dgs_app/config/stage4-release.env",
    "/data/3dgs/3dgs_app/config/stage5-overrides.env",
    "/data1/3dgs/3dgs_app/config/data1-storage.env",
]
PUBLIC_TRANSPORT = "http://127.0.0.1:8080/gsplat"


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            value.update(chunk)
    return value.hexdigest()


def run():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--api",
        choices=("http://127.0.0.1:8770", "http://127.0.0.1:8771"),
        required=True,
    )
    p.add_argument(
        "--dense-refinement", choices=("official", "extended"), default="official"
    )
    p.add_argument(
        "--case",
        action="append",
        required=True,
        help="name|source-path|baseline-job-id",
    )
    p.add_argument("--submit-only", action="store_true")
    a = p.parse_args()
    s = Settings(_env_file=ENV_FILES)
    repo = Path(__file__).resolve().parents[1]
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    if (
        s.reconstruction_variant != "stage5"
        or not s.stage4_enabled
        or s.data_root.resolve() != Path("/data1/3dgs/3dgs_app")
    ):
        raise RuntimeError("unexpected production queue/storage")
    if subprocess.check_output(
        ["git", "-C", str(repo), "status", "--porcelain"], text=True
    ).strip():
        raise RuntimeError("experimental release must be committed and clean")
    a.output.mkdir(parents=True, exist_ok=True)
    with httpx.Client(trust_env=False, timeout=120) as c:

        def login():
            r = c.post(
                PUBLIC_TRANSPORT + "/api/v1/auth/token",
                json={"username": s.admin_username, "password": s.admin_password},
            )
            r.raise_for_status()
            c.headers["Authorization"] = "Bearer " + r.json()["access_token"]

        def call(method, base, path, **kwargs):
            r = c.request(method, base + path, **kwargs)
            if method == "GET" and r.status_code == 401:
                login()
                r = c.request(method, base + path, **kwargs)
            r.raise_for_status()
            return r.json()

        login()
        call("GET", a.api, "/api/v1/health/ready")
        ledgers = []
        for case in a.case:
            name, filename, baseline = case.split("|", 2)
            if Path(name).name != name or name in (".", ".."):
                raise ValueError("invalid case name")
            folder = a.output / name
            folder.mkdir(exist_ok=True)
            audit = folder / "api-audit.json"
            ledger = json.loads(audit.read_text()) if audit.exists() else None
            if ledger is not None and not ledger.get("job_id"):
                raise RuntimeError(
                    "uncertain prior admission: reconcile audit before any POST"
                )
            if ledger is None:
                source = Path(filename).resolve(strict=True)
                sha = digest(source)
                reference = call("GET", PUBLIC_TRANSPORT, "/api/v1/jobs/" + baseline)
                reference_upload = call(
                    "GET", PUBLIC_TRANSPORT, "/api/v1/uploads/" + reference["upload_id"]
                )
                if reference_upload["sha256"] != sha:
                    raise ValueError("baseline and experiment are different videos")
                write_json(folder / "baseline-job.json", reference)
                ledger = {
                    "name": name,
                    "source": str(source),
                    "size_bytes": source.stat().st_size,
                    "sha256": sha,
                    "baseline_job_id": baseline,
                    "api": a.api,
                    "public_api": s.public_base_url,
                    "code_commit": commit,
                    "variant": "stage5",
                    "quality_profile": "ooosplat-hq",
                    "dense_refinement": a.dense_refinement,
                    "state": "reserving",
                }
                write_json(audit, ledger)
                upload = call(
                    "POST",
                    a.api,
                    "/api/v1/uploads",
                    json={
                        "filename": f"HQ-{name}.mp4",
                        "size_bytes": ledger["size_bytes"],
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
                r = c.post(
                    endpoint,
                    headers={
                        "Tus-Resumable": "1.0.0",
                        "Upload-Length": str(ledger["size_bytes"]),
                        "Upload-Metadata": metadata,
                    },
                )
                r.raise_for_status()
                location = urljoin(endpoint, r.headers["Location"])
                if not location.startswith(endpoint):
                    raise ValueError("unexpected TUS location")
                offset = 0
                with source.open("rb") as stream:
                    while chunk := stream.read(4 * 1024 * 1024):
                        r = c.patch(
                            location,
                            content=chunk,
                            headers={
                                "Tus-Resumable": "1.0.0",
                                "Upload-Offset": str(offset),
                                "Content-Type": "application/offset+octet-stream",
                            },
                        )
                        r.raise_for_status()
                        offset = int(r.headers["Upload-Offset"])
                verified = call(
                    "POST", a.api, f"/api/v1/uploads/{upload['id']}/complete"
                )
                if verified["status"] != "ready" or verified["sha256"] != sha:
                    raise ValueError("upload integrity verification failed")
                ledger.update(state="submitting", upload_bytes=offset)
                write_json(audit, ledger)
                job = call(
                    "POST", a.api, "/api/v1/jobs", json={"upload_id": upload["id"]}
                )
                ledger.update(job_id=job["id"], state="submitted")
                write_json(audit, ledger)
                # No private environment/plan is included in report artifacts.
                plan_path = s.data_root / "stage5/plans" / (job["id"] + ".json")
                plan = json.loads(plan_path.read_text())
                if (
                    plan["script"]
                    != str(repo / "scripts/run_scene_hybrid_experiment.sh")
                    or plan["quality_profile"] != "ooosplat-hq"
                    or plan["dense_refinement"] != a.dense_refinement
                ):
                    raise RuntimeError("admission did not pin the intended release")
                visible = call("GET", PUBLIC_TRANSPORT, "/api/v1/jobs/" + job["id"])
                write_json(folder / "job-status.json", visible)
                print(
                    json.dumps(
                        {
                            "submitted": name,
                            "job_id": job["id"],
                            "app_visible": True,
                            "source_sha_verified": True,
                        }
                    ),
                    flush=True,
                )
            ledgers.append(ledger)
        if a.submit_only:
            return
        deadline = time.monotonic() + 24 * 3600
        while time.monotonic() < deadline:
            rows = []
            for ledger in ledgers:
                job = call("GET", PUBLIC_TRANSPORT, "/api/v1/jobs/" + ledger["job_id"])
                write_json(a.output / ledger["name"] / "job-status.json", job)
                rows.append(
                    {
                        "name": ledger["name"],
                        **{
                            k: job.get(k)
                            for k in (
                                "id",
                                "status",
                                "stage",
                                "progress",
                                "error_code",
                                "error_message",
                                "timing",
                                "result_summary",
                            )
                        },
                    }
                )
            write_json(a.output / "status.json", {"at": time.time(), "jobs": rows})
            print(json.dumps(rows, ensure_ascii=False), flush=True)
            if all(
                row["status"] in ("completed", "failed", "cancelled") for row in rows
            ):
                break
            time.sleep(20)
        client = s.data_root / "api-tests/20261003_aerial_wechat/api_client.py"
        for ledger in ledgers:
            folder = a.output / ledger["name"]
            job = json.loads((folder / "job-status.json").read_text())
            if job["status"] == "completed":
                subprocess.run(
                    [
                        "/data/3dgs/conda_envs/gsplat-service/bin/python",
                        str(client),
                        "fetch",
                        "--audit",
                        str(folder / "api-audit.json"),
                        "--api",
                        PUBLIC_TRANSPORT,
                    ],
                    check=True,
                )
        write_json(a.output / "finished.json", {"at": time.time(), "jobs": rows})


if __name__ == "__main__":
    run()
