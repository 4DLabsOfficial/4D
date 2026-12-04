"""Submit/report a deduplicated corpus through the ONLINE API, with durable audit.

No CLI algorithm calls, automatic retries, deletion, or duplicate uncertain POSTs.
Uses existing validated video uploads and the admin photo snapshot API.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import httpx
from gsplat_service.config import Settings
from gsplat_service.stage4_process import write_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--submit", action="store_true")
    args = parser.parse_args()
    settings = Settings(_env_file="/data/3dgs/3dgs_app/config/stage4-release.env")
    if not settings.stage4_enabled or settings.worldmirror_pipeline_script.parent.parent.name != "gsplat-ppisp-pipeline-stage4":
        raise SystemExit("stage4 is not the selected production release")
    # Traverse the public gateway, not a private CLI/parallel experiment service.
    base = settings.public_base_url.rstrip("/")
    if "127.0.0.1" in base or "localhost" in base:
        raise SystemExit("public production API base is required")
    args.audit.parent.mkdir(parents=True, exist_ok=True)
    sources = sorted(json.loads(args.corpus.read_text())["sources"],
                     key=lambda row: row["kind"] != "video")
    ledger = json.loads(args.audit.read_text()) if args.audit.exists() else {
        "api": base, "created": time.time(), "sources": sources, "submissions": [],
    }
    with httpx.Client(trust_env=False, timeout=300) as client:
        def call(path, data=None):
            response = client.get(base + path) if data is None else client.post(base + path, json=data)
            response.raise_for_status()
            return response.json()
        token = call("/api/v1/auth/token", {"username": settings.admin_username, "password": settings.admin_password})["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        call("/api/v1/health/ready")
        if args.submit:
            if ledger["sources"] != sources:
                raise SystemExit("corpus changed after batch admission; create a separate audit")
            uncertain = [row for row in ledger["submissions"] if not row.get("job_id")]
            if uncertain:
                raise SystemExit("an earlier POST has uncertain outcome; reconcile it before resuming")
            done = {row["sha256"] for row in ledger["submissions"]}
            write_json(args.audit, ledger)
            for source in sources:
                if source["sha256"] in done:
                    continue
                entry = dict(source, state="preparing", admitted_at=time.time())
                ledger["submissions"].append(entry)
                write_json(args.audit, ledger)
                if source["kind"] == "images":
                    upload = call("/api/v1/admin/image-datasets", {
                        "relative_path": source["relative_path"], "name": source["name"],
                    })
                    if upload["sha256"] != source["sha256"]:
                        raise RuntimeError("imported dataset fingerprint differs from corpus")
                    entry["upload_id"] = upload["id"]
                else:
                    upload = call("/api/v1/uploads/" + source["upload_id"])
                    if upload["status"] != "ready" or upload["sha256"] != source["sha256"]:
                        raise RuntimeError("source upload is no longer valid")
                entry["state"] = "submitting"
                entry["previous_jobs"] = [row["id"] for row in call("/api/v1/jobs")]
                write_json(args.audit, ledger)
                job = call("/api/v1/jobs", {"upload_id": entry["upload_id"], "orientation": "auto"})
                entry.update(job_id=job["id"], state="submitted")
                write_json(args.audit, ledger)
                print(json.dumps({"name": entry["name"], "job_id": job["id"], "kind": entry["kind"]}, ensure_ascii=False), flush=True)
        results = []
        for entry in ledger["submissions"]:
            if entry.get("job_id"):
                job = call("/api/v1/jobs/" + entry["job_id"])
                results.append(dict(source=entry["name"], **job))
        write_json(args.audit.with_name(args.audit.stem + "-status.json"), {"updated": time.time(), "jobs": results})
        print(json.dumps({status: sum(job["status"] == status for job in results)
                          for status in ("queued", "running", "completed", "failed", "cancelled")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
