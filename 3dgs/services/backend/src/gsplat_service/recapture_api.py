"""Opt-in, server-to-server experimental recapture API; not an App deployment.

Run independently on loopback, with an operator-owned source registry and data
root. Ordinary main API routes, database, pipeline and platform dispatch stay
unchanged. Cloud App integration is a later, separately authorized step.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from .image_datasets import extract_image_archive
from .recapture_policy import UPSTREAM_REVISION, CameraRelation, ModelCondition
from .recapture_runtime import RecaptureManager, RecaptureSettings, read, save, within

PREFIX = "/v1/3dgs/recapture"


class PreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    upload_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    model_condition: ModelCondition
    camera_relation: CameraRelation = CameraRelation.UNSURE
    quality: Literal["fast", "balanced", "high"] = "balanced"
    allow_fallback: bool = False
    image_matching_strategy: Literal["exhaustive", "sequential"] = "exhaustive"


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    preflight_id: str = Field(pattern=r"^[0-9a-f]{32}$")


def create_recapture_app(
    settings: RecaptureSettings, *, manager_factory=RecaptureManager
) -> FastAPI:
    manager = manager_factory(settings)

    @asynccontextmanager
    async def lifespan(_app):
        manager.start()
        try:
            yield
        finally:
            await asyncio.to_thread(manager.close)

    app = FastAPI(title="SplatCapture Recapture Algorithm API", version="0.1.0", lifespan=lifespan)
    app.state.manager = manager

    def authenticate(authorization: Annotated[str | None, Header()] = None):
        token = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
        if not secrets.compare_digest(token, settings.token):
            raise HTTPException(
                401, "invalid recapture API token", headers={"WWW-Authenticate": "Bearer"}
            )

    authenticated = [Depends(authenticate)]

    async def operation(function, *args):
        try:
            return await asyncio.to_thread(function, *args)
        except (KeyError, FileNotFoundError) as error:
            raise HTTPException(404, "source, upload, preflight or job was not found") from error
        except (ValueError, FileExistsError) as error:
            raise HTTPException(409, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from error

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "experimental": True,
            "upstream_revision": UPSTREAM_REVISION,
            "native_driver_present": settings.driver.is_file(),
            "production_modified": False,
        }

    @app.get(PREFIX + "/sources", dependencies=authenticated)
    def sources():
        return {"sources": manager.list_sources()}

    @app.post(PREFIX + "/uploads", dependencies=authenticated, status_code=201)
    async def upload(
        request: Request, filename: str, x_content_sha256: Annotated[str | None, Header()] = None
    ):
        if (
            len(filename) > 255
            or Path(filename).name != filename
            or any(c in filename for c in "\\\r\n")
        ):
            raise HTTPException(422, "invalid filename")
        suffix = Path(filename).suffix.lower()
        if suffix not in {".mp4", ".mov", ".zip"}:
            raise HTTPException(422, "upload must be MP4, MOV or an image ZIP")
        if x_content_sha256 is not None and (
            len(x_content_sha256) != 64
            or any(c not in "0123456789abcdef" for c in x_content_sha256)
        ):
            raise HTTPException(422, "invalid X-Content-SHA256")
        length = request.headers.get("content-length")
        if length and (not length.isdecimal() or int(length) > settings.max_upload_bytes):
            raise HTTPException(413, "upload exceeds the configured limit")
        identity = uuid.uuid4().hex
        directory = settings.root / "uploads" / identity
        directory.mkdir()
        incoming = directory / ("input" + suffix)
        count = 0
        digest = hashlib.sha256()
        with incoming.open("xb") as target:
            async for block in request.stream():
                count += len(block)
                if count > settings.max_upload_bytes:
                    raise HTTPException(413, "upload exceeds the configured limit")
                digest.update(block)
                target.write(block)
        if count == 0 or (length is not None and count != int(length)):
            raise HTTPException(400, "upload is empty or incomplete")
        if x_content_sha256 and digest.hexdigest() != x_content_sha256:
            raise HTTPException(422, "upload SHA256 does not match")
        prepared = incoming
        if suffix == ".zip":
            prepared = directory / "images"
            try:
                await asyncio.to_thread(
                    extract_image_archive, incoming, prepared, settings.max_upload_bytes
                )
                if any(p.suffix.lower() == ".webp" for p in prepared.iterdir()):
                    raise ValueError("the pinned recapture core accepts JPEG/PNG, not WebP")
            except (ValueError, OSError, zipfile.BadZipFile, Image.DecompressionBombError) as error:
                raise HTTPException(422, f"invalid image ZIP: {error}") from error
        save(
            directory / "upload.json",
            dict(
                upload_id=identity,
                filename=filename,
                input=str(prepared),
                sha256=digest.hexdigest(),
                bytes=count,
            ),
        )
        return {
            "upload_id": identity,
            "filename": filename,
            "bytes": count,
            "sha256": digest.hexdigest(),
        }

    @app.post(PREFIX + "/preflight", dependencies=authenticated)
    async def preflight(body: PreflightRequest):
        return await operation(manager.preflight, body.model_dump(mode="json"))

    @app.post(PREFIX + "/jobs", dependencies=authenticated, status_code=202)
    async def create_job(body: JobRequest):
        return await operation(manager.create_job, body.job_id, body.preflight_id)

    @app.get(PREFIX + "/jobs/{job_id}", dependencies=authenticated)
    async def status(job_id: str):
        state = await operation(manager.state, job_id)
        return manager.public_state(state)

    @app.post(PREFIX + "/jobs/{job_id}/cancel", dependencies=authenticated)
    async def cancel(job_id: str):
        return await operation(manager.cancel, job_id)

    @app.get(PREFIX + "/jobs/{job_id}/artifacts/model.ply", dependencies=authenticated)
    async def model(job_id: str):
        state = await operation(manager.state, job_id)
        if state["status"] != "completed":
            raise HTTPException(409, "a verified model is not available")
        path = within(Path(state["artifact_path"]), settings.root / "jobs" / job_id)
        return FileResponse(path, media_type="application/octet-stream", filename="model.ply")

    return app


def settings_from_environment() -> RecaptureSettings:
    required = {
        key: os.environ[f"GSPLAT_RECAPTURE_{key}"]
        for key in ("ROOT", "SOURCE_ROOT", "SOURCES_MANIFEST", "DRIVER", "ENGINE_DIR", "TOKEN_FILE")
    }
    token_file = Path(required["TOKEN_FILE"])
    if token_file.stat().st_mode & 0o077:
        raise ValueError("the private API token file must have mode 0600")
    engine_file = os.environ.get("GSPLAT_RECAPTURE_ENGINE_ENV_FILE")
    engine_environment = read(Path(engine_file)) if engine_file else {}
    return RecaptureSettings(
        root=Path(required["ROOT"]),
        source_root=Path(required["SOURCE_ROOT"]),
        sources_manifest=Path(required["SOURCES_MANIFEST"]),
        driver=Path(required["DRIVER"]),
        engine_dir=Path(required["ENGINE_DIR"]),
        token=token_file.read_text().strip(),
        engine_environment=engine_environment,
        workers=int(os.environ.get("GSPLAT_RECAPTURE_WORKERS", "1")),
        gpus=tuple(
            int(x) for x in os.environ.get("GSPLAT_RECAPTURE_GPUS", "1,2,3,4,5,0").split(",")
        ),
    )


def main() -> None:
    import uvicorn

    settings = settings_from_environment()
    uvicorn.run(
        create_recapture_app(settings),
        host="127.0.0.1",
        port=int(os.environ.get("GSPLAT_RECAPTURE_PORT", "18766")),
    )


if __name__ == "__main__":
    main()
