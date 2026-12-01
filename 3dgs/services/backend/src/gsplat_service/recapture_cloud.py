"""Opt-in cloud test gateway. No production API, queue or platform dispatch changes.

Platform credentials are validated against the pinned platform, never against a
client-provided URL. Private algorithm credentials never enter an installation.
Original source projects require an explicit tenant/user ACL in this service.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import secrets
import signal
import subprocess
import threading
import time
import traceback
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from .image_datasets import extract_image_archive
from .media import sha256_file
from .recapture_api import settings_from_environment
from .recapture_runtime import IDENTIFIER, TERMINAL, RecaptureManager, read, save, within

PREFIX = "/api/v1/recapture"
CHUNK = 5 * 1024**2


@dataclass(frozen=True)
class Owner:
    customer: int
    user: int
    username: str

    @property
    def key(self):
        return f"{self.customer}:{self.user}"


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=240)
    bytes: int = Field(gt=0, le=32 * 1024**3)


class CloudJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    source_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    upload_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    model_condition: Literal["good", "appearance", "geometry", "unsure"] = "good"
    camera_relation: Literal["same", "different", "unsure"] = "unsure"


class PlatformAuth:
    def __init__(self, platform: str):
        if platform != "https://neux-omnidata.neuvision.cn/api":
            raise ValueError(
                "cloud test authentication must use the configured production platform"
            )
        self.platform = platform

    async def __call__(self, authorization: Annotated[str | None, Header()] = None):
        if (
            not authorization
            or not authorization.startswith("Bearer ")
            or len(authorization) > 16384
        ):
            raise HTTPException(401, "Sign in to the cloud platform first")
        # No token cache: logout/revocation is respected on every mutation.
        try:
            async with httpx.AsyncClient(
                timeout=20, trust_env=False, follow_redirects=False
            ) as client:
                response = await client.get(
                    self.platform + "/auth/profile", headers={"Authorization": authorization}
                )
        except httpx.HTTPError as error:
            raise HTTPException(503, "Unable to verify the platform session. Please try again later.") from error
        if response.status_code in (401, 403):
            raise HTTPException(response.status_code, "The platform session has expired or access is denied")
        if response.status_code != 200:
            raise HTTPException(503, "Platform authentication is temporarily unavailable")
        try:
            body = response.json()
            profile = body.get("data", body)
            customer, user = profile["customer_id"], profile["id"]
            if type(customer) is not int or customer < 1 or type(user) is not int or user < 1:
                raise ValueError("invalid platform identity")
            return Owner(customer, user, str(profile["username"]))
        except (ValueError, KeyError, TypeError) as error:
            raise HTTPException(403, "The platform did not return a valid tenant and user identity") from error


class CloudRecapture:
    def __init__(self, manager, acl: Path, selector: Path, main_scripts: Path, python: Path):
        self.native = manager
        self.root = manager.settings.root / "cloud"
        self.acl = acl
        self.selector, self.main_scripts, self.python = selector, main_scripts, python
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cloud-rec-prepare")
        self.futures = {}
        self.processes = {}

    def start(self):
        self.root.mkdir(parents=True, exist_ok=True)
        for path in self.root.glob("jobs/*/state.json"):
            state = read(path)
            if state.get("native_started"):
                native = self.native.state(state["job_id"])
                if native["status"] in TERMINAL:
                    state.update(
                        status=native["status"],
                        stage=native["stage"],
                        cancel_requested=native.get("cancel_requested", False),
                    )
                    save(path, state)
                continue
            if state["status"] not in TERMINAL and not state.get("native_started"):
                state.update(
                    status="interrupted", stage="interrupted", error="The service restarted. Submit the recapture again."
                )
                save(path, state)

    def close(self):
        for identity in list(self.futures):
            path = self.root / "jobs" / identity / "state.json"
            if path.exists() and read(path)["status"] not in TERMINAL:
                with self.lock:
                    state = read(path)
                    if state.get("native_started"):
                        continue  # Native manager owns cancellation and process draining.
                    state["cancel_requested"] = True
                    save(path, state)
        self.pool.shutdown(wait=True)

    def owned(self, kind, identity, owner):
        if not IDENTIFIER.fullmatch(identity):
            raise HTTPException(404, "Record not found")
        path = self.root / kind / identity / "state.json"
        try:
            value = read(path)
        except FileNotFoundError as error:
            raise HTTPException(404, "Record not found") from error
        if value["owner"] != owner.key:
            raise HTTPException(404, "Record not found")
        return value

    def source_allowed(self, identity, owner):
        entry = read(self.native.settings.sources_manifest).get(identity, {})
        if entry.get("job_id"):
            try:
                state = self.owned("jobs", entry["job_id"], owner)
                return self.native.state(state["job_id"])["status"] == "completed"
            except (HTTPException, FileNotFoundError):
                return False
        acl = read(self.acl).get(identity)
        return bool(
            acl
            and acl.get("customer_id") == owner.customer
            and acl.get("username") == owner.username
        )

    def sources(self, owner):
        registry = read(self.native.settings.sources_manifest)
        rows = []
        for row in self.native.list_sources():
            if not self.source_allowed(row["source_id"], owner):
                continue
            # IDs are assigned by the server registry, not by a client name/path.
            entry = registry[row["source_id"]]
            public = dict(row)
            dataset = entry.get("dataset_id")
            if type(dataset) is int and dataset > 0:
                public["dataset_id"] = dataset
                revision = entry.get("external_job_id")
                if isinstance(revision, str) and IDENTIFIER.fullmatch(revision):
                    public["external_job_id"] = revision
            rows.append(public)
        return rows

    def reserve(self, owner, body):
        if not any(
            self.source_allowed(row["source_id"], owner) for row in self.native.list_sources()
        ):
            raise HTTPException(403, "No recapture experiment project has been assigned to this account")
        filename = body.filename
        if (
            Path(filename).name != filename
            or any(c in filename for c in "\\\r\n")
            or Path(filename).suffix.lower() not in (".mp4", ".mov", ".zip")
        ):
            raise HTTPException(422, "Select an MP4, MOV, or ZIP of JPEG or PNG images")
        identity = uuid.uuid4().hex
        folder = self.root / "uploads" / identity
        folder.mkdir(parents=True)
        (folder / "input.bin").touch()
        state = dict(
            upload_id=identity,
            owner=owner.key,
            filename=filename,
            bytes=body.bytes,
            received=0,
            complete=False,
        )
        save(folder / "state.json", state)
        return {k: state[k] for k in ("upload_id", "filename", "bytes", "received", "complete")} | {
            "chunk_bytes": CHUNK
        }

    def chunk(self, owner, identity, offset, block):
        with self.lock:
            state = self.owned("uploads", identity, owner)
            target = self.root / "uploads" / identity / "input.bin"
            if (
                state["complete"]
                or not block
                or len(block) > CHUNK
                or offset + len(block) > state["bytes"]
            ):
                raise HTTPException(409, "Upload chunk state does not match")
            if offset < state["received"]:
                with target.open("rb") as stream:
                    stream.seek(offset)
                    if (
                        stream.read(len(block)) == block
                        and offset + len(block) <= state["received"]
                    ):
                        return {"received": state["received"]}
                raise HTTPException(409, "A repeated upload chunk has different contents")
            if offset != state["received"]:
                raise HTTPException(409, "Upload chunks must be contiguous")
            with target.open("r+b") as stream:
                stream.truncate(state["received"])
                stream.seek(offset)
                stream.write(block)
                stream.flush()
                os.fsync(stream.fileno())
            state["received"] += len(block)
            save(target.parent / "state.json", state)
            return {"received": state["received"]}

    def complete(self, owner, identity):
        with self.lock:
            state = self.owned("uploads", identity, owner)
            if state["complete"]:
                return {"upload_id": identity, "complete": True}
            if state["received"] != state["bytes"]:
                raise HTTPException(409, "The file upload is incomplete")
            raw = self.root / "uploads" / identity / "input.bin"
            destination = self.native.settings.root / "uploads" / identity
            destination.mkdir(exist_ok=True)
            suffix = Path(state["filename"]).suffix.lower()
            # Same filesystem hard link: no redundant large-file copy. Private
            # immutable input is never touched by subsequent chunk requests.
            incoming = destination / ("input" + suffix)
            if not incoming.exists():
                os.link(raw, incoming)
            prepared = incoming
            if suffix == ".zip":
                prepared = destination / "images"
                try:
                    if not prepared.exists():
                        temporary = destination / ("extract-" + uuid.uuid4().hex)
                        extract_image_archive(
                            incoming, temporary, self.native.settings.max_upload_bytes
                        )
                        images = [p for p in temporary.iterdir() if not p.name.startswith(".")]
                        if not 2 <= len(images) <= 600 or any(
                            p.suffix.lower() not in (".jpg", ".jpeg", ".png") for p in images
                        ):
                            raise ValueError("recapture accepts 2-600 JPEG/PNG")
                        temporary.rename(prepared)
                except (
                    ValueError,
                    OSError,
                    zipfile.BadZipFile,
                    Image.DecompressionBombError,
                ) as error:
                    raise HTTPException(422, "Invalid image ZIP. Recapture accepts JPEG and PNG only.") from error
            save(
                destination / "upload.json",
                dict(
                    upload_id=identity,
                    filename=state["filename"],
                    input=str(prepared),
                    sha256=sha256_file(incoming),
                    bytes=state["bytes"],
                ),
            )
            state["complete"] = True
            save(raw.parent / "state.json", state)
            return {"upload_id": identity, "complete": True}

    def create(self, owner, body):
        with self.lock:
            path = self.root / "jobs" / body.job_id / "state.json"
            if path.exists():
                previous = self.owned("jobs", body.job_id, owner)
                if previous["request"] != body.model_dump():
                    raise HTTPException(409, "This job ID is already used by a different request")
                return self.public(previous)
            if not self.source_allowed(body.source_id, owner):
                raise HTTPException(404, "No full source project is available. Choose an experiment with a retained source project.")
            if not self.owned("uploads", body.upload_id, owner)["complete"]:
                raise HTTPException(409, "Finish uploading the input first")
            state = dict(
                job_id=body.job_id,
                owner=owner.key,
                request=body.model_dump(),
                status="queued",
                stage="queued",
                progress=0,
                created_at=time.time(),
                started_at=None,
                preparation_seconds=0,
                processing_seconds=0,
                queue_wait_seconds=0,
                native_started=False,
                cancel_requested=False,
                source_id=body.source_id,
                filename=self.owned("uploads", body.upload_id, owner)["filename"],
            )
            save(path, state)
            self.futures[body.job_id] = self.pool.submit(self.prepare, body.job_id)
            return self.public(state)

    def change(self, identity, **fields):
        with self.lock:
            path = self.root / "jobs" / identity / "state.json"
            state = read(path)
            state.update(fields)
            save(path, state)
            return state

    def prepare(self, identity):
        folder = self.root / "jobs" / identity
        started = time.monotonic()
        try:
            state = read(folder / "state.json")
            if state["cancel_requested"]:
                self.change(identity, status="cancelled", stage="cancelled")
                return
            self.change(
                identity,
                status="running",
                stage="selecting",
                progress=2,
                started_at=time.time(),
                queue_wait_seconds=time.time() - state["created_at"],
            )
            request = state["request"]
            upload = request["upload_id"]
            incoming = self.native.upload_path(upload)
            if incoming.is_file():
                with (folder / "selection.log").open("xb") as log:
                    process = subprocess.Popen(
                        [
                            str(self.python),
                            str(self.selector),
                            str(incoming),
                            str(folder / "selection"),
                            "--main-scripts",
                            str(self.main_scripts),
                            "--max-frames",
                            "600",
                        ],
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                        env={
                            k: v
                            for k, v in os.environ.items()
                            if k.lower() not in ("all_proxy", "http_proxy", "https_proxy")
                        },
                    )
                    self.processes[identity] = process
                    while process.poll() is None:
                        if (
                            read(folder / "state.json")["cancel_requested"]
                            or time.monotonic() - started > 3600
                        ):
                            os.killpg(process.pid, signal.SIGTERM)
                            try:
                                process.wait(timeout=10)
                            except subprocess.TimeoutExpired:
                                os.killpg(process.pid, signal.SIGKILL)
                                process.wait()
                            raise RuntimeError("selection cancelled or timed out")
                        time.sleep(0.25)
                    if process.returncode:
                        raise RuntimeError("Best-N selection failed")
                selected = folder / "selection" / "images"
                receipt = read(self.native.settings.root / "uploads" / upload / "upload.json")
                receipt["input"] = str(selected)
                # Keep prepared assets under this upload's strict native scope.
                target = self.native.settings.root / "uploads" / upload / "selected"
                if not target.exists():
                    target.mkdir()
                    for image in selected.iterdir():
                        os.link(image, target / image.name)
                receipt["input"] = str(target)
                save(self.native.settings.root / "uploads" / upload / "upload.json", receipt)
            if read(folder / "state.json")["cancel_requested"]:
                raise RuntimeError("cancelled")
            self.change(identity, stage="checking", progress=10)
            result = self.native.preflight(
                dict(
                    source_id=request["source_id"],
                    upload_id=upload,
                    model_condition=request["model_condition"],
                    camera_relation=request["camera_relation"],
                    quality="balanced",
                    allow_fallback=False,
                    image_matching_strategy=(
                        "exhaustive"
                        if Path(state["filename"]).suffix.lower() == ".zip"
                        else "sequential"
                    ),
                )
            )
            with self.lock:
                if read(folder / "state.json")["cancel_requested"]:
                    raise RuntimeError("cancelled")
                self.native.create_job(identity, result["preflight_id"])
                self.change(
                    identity,
                    native_started=True,
                    stage="queued",
                    preparation_seconds=time.monotonic() - started,
                )
        except Exception:
            with (folder / "prepare-error.log").open("a") as stream:
                traceback.print_exc(file=stream)
            cancelled = read(folder / "state.json")["cancel_requested"]
            self.change(
                identity,
                status="cancelled" if cancelled else "failed",
                stage="cancelled" if cancelled else "failed",
                preparation_seconds=time.monotonic() - started,
                error=None
                if cancelled
                else "Recapture preparation did not complete. The original model was not changed. Contact support.",
            )
        finally:
            self.processes.pop(identity, None)

    def public(self, state):
        result = {
            k: state.get(k)
            for k in (
                "job_id",
                "source_id",
                "filename",
                "status",
                "stage",
                "progress",
                "error",
                "created_at",
                "started_at",
                "preparation_seconds",
                "queue_wait_seconds",
            )
        }
        prep = state["preparation_seconds"]
        if state["native_started"]:
            native = self.native.public_state(self.native.state(state["job_id"]))
            allowed = {
                "status",
                "stage",
                "stage_progress",
                "completed_at",
                "error_code",
                "error_display_code",
                "error_retryable",
                "registered_new_images",
                "registered_total_images",
                "gaussians",
                "derived_source_id",
                "source_unchanged",
                "artifacts",
                "actual_plan",
                "gpu",
                "normal_parameters_version",
                "reconstruction_fallbacks",
                "training_fallbacks",
            }
            result.update({key: value for key, value in native.items() if key in allowed})
            if native.get("error"):
                result["error"] = native["error"]
            result["progress"] = 15 + 0.85 * float(native["progress"])
            result["processing_seconds"] = prep + native.get("processing_seconds", 0)
            result["queue_wait_seconds"] = state["queue_wait_seconds"] + native.get(
                "queue_wait_seconds", 0
            )
        else:
            if state["status"] == "queued" and state["started_at"] is None:
                result["queue_wait_seconds"] = max(0, time.time() - state["created_at"])
            result["processing_seconds"] = prep or (
                max(0, time.time() - state["started_at"]) if state["started_at"] else 0
            )
        return result


def create_cloud_app(
    settings,
    *,
    acl: Path,
    selector: Path,
    main_scripts: Path,
    python: Path,
    auth=None,
    manager_factory=RecaptureManager,
):
    manager = manager_factory(settings)
    cloud = CloudRecapture(manager, acl, selector, main_scripts, python)
    authenticate = auth or PlatformAuth("https://neux-omnidata.neuvision.cn/api")
    owner_dependency = Depends(authenticate)

    @asynccontextmanager
    async def lifespan(app):
        manager.start()
        cloud.start()
        yield
        await asyncio.to_thread(cloud.close)
        await asyncio.to_thread(manager.close)

    app = FastAPI(title="SplatCapture Cloud Recapture TEST", lifespan=lifespan)
    app.state.cloud = cloud
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "https://localhost",
            "http://localhost",
            "capacitor://localhost",
            "http://127.0.0.1:4176",
            "http://localhost:4176",
            "http://10.42.0.1:4176",
        ],
        allow_methods=["GET", "POST", "PUT", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Range"],
    )

    @app.get("/health")
    def health():
        return {"status": "ok", "experimental": True, "production_modified": False}

    @app.get(PREFIX + "/sources")
    def sources(owner: Owner = owner_dependency):
        return {"sources": cloud.sources(owner)}

    @app.post(PREFIX + "/uploads", status_code=201)
    def reserve(body: UploadRequest, owner: Owner = owner_dependency):
        return cloud.reserve(owner, body)

    @app.get(PREFIX + "/uploads/{identity}")
    def upload_status(identity: str, owner: Owner = owner_dependency):
        return {k: v for k, v in cloud.owned("uploads", identity, owner).items() if k != "owner"}

    @app.put(PREFIX + "/uploads/{identity}/chunks/{offset}")
    async def chunk(identity: str, offset: int, request: Request, owner: Owner = owner_dependency):
        if offset < 0:
            raise HTTPException(422, "Invalid upload chunk offset")
        cloud.owned("uploads", identity, owner)
        block = bytearray()
        async for part in request.stream():
            block.extend(part)
            if len(block) > CHUNK:
                raise HTTPException(413, "An upload chunk cannot exceed 5 MiB")
        return await asyncio.to_thread(cloud.chunk, owner, identity, offset, bytes(block))

    @app.post(PREFIX + "/uploads/{identity}/complete")
    async def complete(identity: str, owner: Owner = owner_dependency):
        return await asyncio.to_thread(cloud.complete, owner, identity)

    @app.post(PREFIX + "/jobs", status_code=202)
    def create(body: CloudJobRequest, owner: Owner = owner_dependency):
        return cloud.create(owner, body)

    @app.get(PREFIX + "/jobs")
    def jobs(owner: Owner = owner_dependency):
        values = [read(path) for path in (cloud.root / "jobs").glob("*/state.json")]
        values = sorted(
            (v for v in values if v["owner"] == owner.key),
            key=lambda v: v["created_at"],
            reverse=True,
        )[:200]
        return {"jobs": [cloud.public(value) for value in values]}

    @app.get(PREFIX + "/jobs/{identity}")
    def status(identity: str, owner: Owner = owner_dependency):
        return cloud.public(cloud.owned("jobs", identity, owner))

    @app.post(PREFIX + "/jobs/{identity}/cancel")
    def cancel(identity: str, owner: Owner = owner_dependency):
        with cloud.lock:
            state = cloud.owned("jobs", identity, owner)
            if cloud.public(state)["status"] not in TERMINAL:
                cloud.change(
                    identity, cancel_requested=True, status="cancelling", stage="cancelling"
                )
                if state["native_started"]:
                    future = manager.futures.get(identity)
                    if future and future.cancel():
                        manager.update(
                            identity,
                            status="cancelled",
                            stage="cancelled",
                            cancel_requested=True,
                            completed_at=time.time(),
                        )
                    else:
                        manager.cancel(identity)
                else:
                    future = cloud.futures.get(identity)
                    if future and future.cancel():
                        cloud.change(identity, status="cancelled", stage="cancelled")
            return cloud.public(read(cloud.root / "jobs" / identity / "state.json"))

    def artifact(identity):
        state = manager.state(identity)
        if state["status"] != "completed":
            raise HTTPException(409, "The model is not ready")
        return within(Path(state["artifact_path"]), settings.root / "jobs" / identity)

    @app.post(PREFIX + "/jobs/{identity}/model-ticket")
    def ticket(identity: str, owner: Owner = owner_dependency):
        cloud.owned("jobs", identity, owner)
        path = artifact(identity)
        expires = int(time.time()) + 900
        signature = hmac.new(
            settings.token.encode(), f"model:{identity}:{expires}".encode(), hashlib.sha256
        ).hexdigest()
        return {
            "path": f"{PREFIX}/models/{identity}.ply?expires={expires}&signature={signature}",
            "bytes": path.stat().st_size,
            "expires_at": expires,
        }

    @app.get(PREFIX + "/models/{identity}.ply")
    def model(identity: str, expires: int, signature: str):
        if not IDENTIFIER.fullmatch(identity) or not time.time() < expires <= time.time() + 901:
            raise HTTPException(403, "The model link has expired")
        expected = hmac.new(
            settings.token.encode(), f"model:{identity}:{expires}".encode(), hashlib.sha256
        ).hexdigest()
        if not secrets.compare_digest(expected, signature):
            raise HTTPException(403, "The model link is invalid")
        return FileResponse(
            artifact(identity), filename="model.ply", media_type="application/octet-stream"
        )

    @app.post(PREFIX + "/sources/{identity}/model-ticket")
    def source_ticket(identity: str, owner: Owner = owner_dependency):
        if not cloud.source_allowed(identity, owner):
            raise HTTPException(404, "The source project does not exist")
        base = manager.source_path(identity)
        try:
            path = within(base / "final.ply", base)
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(409, "The original model is temporarily unavailable") from error
        expires = int(time.time()) + 900
        signature = hmac.new(
            settings.token.encode(), f"source:{identity}:{expires}".encode(), hashlib.sha256
        ).hexdigest()
        return {
            "path": (
                f"{PREFIX}/source-models/{identity}.ply?expires={expires}&signature={signature}"
            ),
            "bytes": path.stat().st_size,
            "expires_at": expires,
        }

    @app.get(PREFIX + "/source-models/{identity}.ply")
    def original_model(identity: str, expires: int, signature: str):
        if not IDENTIFIER.fullmatch(identity) or not time.time() < expires <= time.time() + 901:
            raise HTTPException(403, "The model link has expired")
        expected = hmac.new(
            settings.token.encode(), f"source:{identity}:{expires}".encode(), hashlib.sha256
        ).hexdigest()
        if not secrets.compare_digest(expected, signature):
            raise HTTPException(403, "The model link is invalid")
        base = manager.source_path(identity)
        return FileResponse(
            within(base / "final.ply", base),
            filename="model.ply",
            media_type="application/octet-stream",
        )

    return app


def main():
    import uvicorn

    settings = settings_from_environment()
    app = create_cloud_app(
        settings,
        acl=Path(os.environ["GSPLAT_RECAPTURE_CLOUD_ACL"]),
        selector=Path(os.environ["GSPLAT_RECAPTURE_SELECTOR"]),
        main_scripts=Path(os.environ["GSPLAT_RECAPTURE_MAIN_SCRIPTS"]),
        python=Path(os.environ["GSPLAT_RECAPTURE_SELECTOR_PYTHON"]),
    )
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ.get("GSPLAT_RECAPTURE_CLOUD_PORT", "18771")),
        access_log=False,
    )


if __name__ == "__main__":
    main()
