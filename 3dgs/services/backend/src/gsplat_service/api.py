from __future__ import annotations

import asyncio
import base64
import hmac
import json
import math
import mimetypes
import os
import shutil
import subprocess
import time
import zipfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

import httpx
import redis
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload

from .auth import (
    authenticate_credentials,
    decode_artifact_ticket,
    get_current_user,
    issue_access_token,
    issue_artifact_ticket,
)
from .config import Settings, get_settings
from .cloud_web import cloud_web_router
from .database import (
    create_database_engine,
    create_session_factory,
    get_session,
    initialize_database,
)
from .external_protocol import accept_external_job
from .image_datasets import (
    IMAGE_ARCHIVE_TYPE,
    IMAGE_DATASET_TYPE,
    IMAGE_SUFFIXES,
    extract_image_archive,
    snapshot_images,
)
from .job_timing import read_job_timings
from .media import probe_video, sha256_file
from .models import Artifact, ExternalJob, Job, JobEvent, PlatformQualitySelection, Upload, utcnow
from .ooosplat_quality import preset_quality, quality_preset
from .processing_phases import PHASES, stage_label
from .public_errors import for_job, reconstruction_error
from .repository import TERMINAL_JOB_STATUSES, add_artifact, append_event, new_id
from .result_summary import load_summary, published_result, reconstruction_result
from .schemas import (
    AdminJobRead,
    ArtifactAccessRead,
    ArtifactRead,
    EventRead,
    ExternalAcceptRead,
    ExternalCancelRead,
    ExternalCancelRequest,
    ExternalJobRequest,
    ExternalProgressRead,
    HealthRead,
    ImageDatasetImport,
    JobCreate,
    JobDeleteRead,
    JobRead,
    LoginRequest,
    PlatformProcessingStartRead,
    QualitySelection,
    ReconstructionResultRead,
    RenderedImageRead,
    RenderedImagesRead,
    TokenResponse,
    UploadCreate,
    UploadRead,
)
from .tus_hooks import router as tus_hooks_router

SessionDep = Annotated[Session, Depends(get_session)]
CurrentUser = Annotated[str, Depends(get_current_user)]


class AppStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: dict):
        response = await super().get_response(path, scope)
        if response.media_type == "text/html":
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response


def _default_enqueue(job_id: str) -> str:
    from .celery_app import celery_app

    result = celery_app.send_task("gsplat.run_training", args=[job_id], queue="gpu")
    return result.id


def _artifact_read(artifact: Artifact, prefix: str) -> ArtifactRead:
    return ArtifactRead(
        id=artifact.id,
        kind=artifact.kind,
        filename=artifact.filename,
        content_type=artifact.content_type,
        size_bytes=artifact.size_bytes,
        sha256=artifact.sha256,
        download_url=f"{prefix}/artifacts/{artifact.id}/download",
    )


def _artifact_access_read(settings: Settings, owner: str, artifact: Artifact) -> ArtifactAccessRead:
    ticket, expires_in = issue_artifact_ticket(settings, owner, artifact.id)
    filename = quote(artifact.filename, safe="")
    root = settings.public_base_url.rstrip("/")
    url = f"{root}/api/v1/artifacts/{artifact.id}/content/{filename}?ticket={ticket}"
    return ArtifactAccessRead(url=url, expires_in=expires_in)


def _result_summary(job: Job) -> ReconstructionResultRead | None:
    summary_path = next(
        (Path(item.path) for item in job.artifacts if item.kind == "summary"),
        None,
    )
    if summary_path is None and job.project_path:
        summary_path = Path(job.project_path) / "summary.json"
    summary = load_summary(summary_path) if summary_path is not None else None
    if summary is not None:
        return reconstruction_result(summary)
    # Cloud source/model files are removed after delivery. Retain only the
    # existing small callback record, not a second copy of cloud artifacts.
    if job.owner.startswith("platform:") and job.external_job is not None:
        return published_result(job.external_job.output_json)
    return None


def _job_read(job: Job, prefix: str) -> JobRead:
    failure = for_job(job) or {}
    return JobRead(
        id=job.id,
        input_name=job.upload.filename if job.upload else None,
        input_kind="images"
        if job.upload and job.upload.content_type == IMAGE_DATASET_TYPE
        else "video",
        upload_id=job.upload_id,
        retry_of_job_id=job.retry_of_job_id,
        preset=job.preset,
        quality=preset_quality(job.preset),
        orientation=job.orientation,
        status=job.status,
        stage=job.stage,
        stage_label=stage_label(job.status, job.stage),
        progress=job.progress,
        stage_progress=job.stage_progress,
        gpu_index=job.gpu_index,
        cancel_requested=job.cancel_requested,
        error_code=failure.get("code"),
        error_message=failure.get("message"),
        error_display_code=failure.get("display_code"),
        error_retryable=failure.get("retryable"),
        warning_message=None,  # Internal warning strings are not a public contract.
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        artifacts=[_artifact_read(item, prefix) for item in job.artifacts],
        result_summary=_result_summary(job),
    )


def _admin_job_read(job: Job, prefix: str) -> AdminJobRead:
    external = job.external_job
    return AdminJobRead(
        **_job_read(job, prefix).model_dump(),
        owner=job.owner,
        source="platform" if external is not None else "local",
        platform_job_id=external.platform_job_id if external is not None else None,
        platform_dataset_id=external.dataset_id if external is not None else None,
        platform_dataset_name=external.dataset_name if external is not None else None,
        callback_status=external.callback_status if external is not None else None,
    )


def _upload_read(upload: Upload, settings: Settings, include_tus: bool = False) -> UploadRead:
    return UploadRead(
        id=upload.id,
        filename=upload.filename,
        size_bytes=upload.size_bytes,
        received_bytes=upload.received_bytes,
        content_type=upload.content_type,
        status=upload.status,
        sha256=upload.actual_sha256,
        tus_endpoint=settings.tus_public_url if include_tus else None,
        tus_metadata={"uploadId": upload.id} if include_tus else None,
        probe=json.loads(upload.probe_json) if upload.probe_json else None,
        error_message=(
            reconstruction_error(
                "INPUT_ARCHIVE_INVALID" if upload.content_type == IMAGE_DATASET_TYPE else "INPUT_VIDEO_INVALID"
            )["message"] if upload.error_message else None
        ),
        created_at=upload.created_at,
        completed_at=upload.completed_at,
    )


def _owned_job(session: Session, job_id: str, owner: str) -> Job:
    job = session.scalar(
        select(Job).where(Job.id == job_id, Job.owner == owner).options(selectinload(Job.artifacts))
    )
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job


def _public_event(event: JobEvent, job: Job | None) -> EventRead:
    if event.level == "error" or event.stage == "failed":
        failure = (for_job(job) if job is not None else None) or reconstruction_error()
        label = failure["message"]
    elif event.kind == "timing" and event.message in PHASES:
        label = PHASES[event.message][0]
    else:
        label = stage_label(event.stage, event.stage)
    return EventRead.model_validate(event).model_copy(update={"message": label})


def _safe_child(path: Path, root: Path, label: str) -> Path:
    resolved_root = root.resolve()
    resolved = path.resolve()
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise HTTPException(status_code=409, detail=f"unsafe {label} path")
    return resolved


def _logical_size(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file() or path.is_symlink():
        return path.lstat().st_size
    total = 0
    for child in path.rglob("*"):
        try:
            if child.is_file() or child.is_symlink():
                total += child.lstat().st_size
        except OSError:
            continue
    return total


def create_app(
    settings: Settings | None = None,
    *,
    enqueue_job: Callable[[str], str] | None = None,
    queue_readiness_check: Callable[[], None] | None = None,
) -> FastAPI:
    selected_settings = settings or get_settings()
    selected_settings.validate_runtime()
    engine = create_database_engine(selected_settings)
    session_factory = create_session_factory(engine)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        selected_settings.ensure_directories()
        initialize_database(engine)
        yield
        engine.dispose()

    application = FastAPI(
        title="Mobile 3DGS Reconstruction API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    application.state.settings = selected_settings
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.enqueue_job = enqueue_job or _default_enqueue

    @application.exception_handler(RequestValidationError)
    async def protect_source_ticket_credentials(request: Request, exc: RequestValidationError):
        route = request.scope.get("route")
        source = exc.body.get("input") if isinstance(exc.body, dict) else None
        if getattr(route, "name", None) == "accept_platform_job" and isinstance(source, dict) and (
            source.get("type") == "job_download_ticket" or "token" in source
        ):
            return JSONResponse(status_code=422, content={"detail": "Invalid source-ticket request."})
        return await request_validation_exception_handler(request, exc)

    def job_reads(jobs, *, admin=False):
        jobs = list(jobs)
        # Historical jobs keep their original stage ledger when the temporary
        # experiment API switches from stage4 to stage6/stage5 and back.
        timings = {}
        timing_events = {}
        if jobs:
            with session_factory() as timing_session:
                for event in timing_session.scalars(select(JobEvent).where(
                    JobEvent.job_id.in_([job.id for job in jobs]),
                    JobEvent.kind.in_(["stage", "timing"]),
                ).order_by(JobEvent.created_at, JobEvent.sequence)):
                    timing_events.setdefault(event.job_id, []).append(event)
        ledger_paths = [
            selected_settings.data_root / variant / "queue.db"
            for variant in (
                "stage4", "stage6", "stage5", "ooosplat-full", "ooosplat-arc-multicamera"
            )
        ]
        if os.environ.get("OOOSPLAT_QUEUE_NAMESPACE"):
            from .ooosplat_experiment import queue_directory

            ledger_paths.append(queue_directory(selected_settings).parent / "queue.db")
        for ledger_path in dict.fromkeys(ledger_paths):
            timings.update(
                read_job_timings(
                    ledger_path,
                    jobs, events_by_job=timing_events,
                )
            )
        result = []
        for job in jobs:
            read = (_admin_job_read if admin else _job_read)(job, "/api/v1")
            read.timing = timings.get(job.id)
            if read.timing is not None:
                read.stage_label = stage_label(job.status, job.stage, read.timing.current_phase)
            if read.result_summary and (
                read.timing is not None or job.stage4_admission is not None
            ):
                # Keep immutable artifact files/SHA unchanged; fix the API's
                # presentation value, including already completed stage4 jobs.
                read.result_summary.elapsed_seconds = (
                    read.timing.processing_seconds if read.timing else None
                )
            result.append(read)
        return result

    application.add_middleware(
        CORSMiddleware,
        allow_origins=selected_settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["Location", "Upload-Offset", "Tus-Resumable"],
    )

    api = APIRouter(prefix="/api/v1")
    external_api = APIRouter(prefix="/v1")

    def external_token_scope(authorization: str | None) -> str:
        expected = selected_settings.external_api_token.get_secret_value()
        bridge_token = selected_settings.mq_bridge_api_token.get_secret_value()
        provided = ""
        if authorization and authorization.lower().startswith("bearer "):
            provided = authorization[7:].strip()
        if expected and hmac.compare_digest(provided, expected):
            return "http"
        if len(bridge_token) >= 32 and hmac.compare_digest(provided, bridge_token):
            return "rocketmq"
        raise HTTPException(status_code=401, detail="invalid third-party API token")

    def require_external_token(authorization: str | None) -> None:
        if external_token_scope(authorization) != "http":
            raise HTTPException(status_code=401, detail="invalid third-party API token")

    @external_api.get("/3dgs/datasets/{dataset_id}/recapture-source", tags=["external-3dgs"])
    def retained_source(dataset_id: int, authorization: Annotated[str | None, Header()] = None):
        require_external_token(authorization)
        if not selected_settings.recapture_enabled:
            return {"available": False, "dataset_id": dataset_id, "reason": "Recapture is disabled."}
        from .recapture_cache import latest, lock, public

        try:
            with lock(selected_settings, exclusive=False):
                return {"available": True, **public(latest(selected_settings, dataset_id))}
        except (OSError, ValueError, KeyError):
            return {"available": False, "dataset_id": dataset_id,
                    "reason": "The full project is unavailable, or only model artifacts were retained for this older job"}

    @external_api.post(
        "/3dgs/jobs",
        response_model=ExternalAcceptRead,
        tags=["external-3dgs"],
    )
    def accept_platform_job(
        body: ExternalJobRequest,
        session: SessionDep,
        authorization: Annotated[str | None, Header()] = None,
    ) -> ExternalAcceptRead:
        if external_token_scope(authorization) != body.result_transport:
            raise HTTPException(status_code=403, detail="token is not allowed for this transport")
        return accept_external_job(
            selected_settings,
            session,
            application.state.enqueue_job,
            body,
        )

    @external_api.get(
        "/3dgs/jobs/{job_id}",
        response_model=ExternalProgressRead,
        tags=["external-3dgs"],
    )
    def platform_job_progress(
        job_id: str,
        session: SessionDep,
        authorization: Annotated[str | None, Header()] = None,
    ) -> ExternalProgressRead:
        # The platform calls this using its existing server-only API token.
        # Personal App tokens must never be accepted here or embedded in APKs.
        is_mq = external_token_scope(authorization) == "rocketmq"
        external = session.get(ExternalJob, job_id)
        if external is None:
            external = session.scalar(
                select(ExternalJob).where(ExternalJob.internal_job_id == job_id)
            )
        if external is None or external.dataset_id.startswith("4dlabs:") != is_mq:
            raise HTTPException(status_code=404, detail="platform job not found")
        job = session.get(Job, external.internal_job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="platform job not found")
        read = job_reads([job])[0]
        return ExternalProgressRead(
            job_id=external.platform_job_id,
            dataset_id=int(external.dataset_id.removeprefix("4dlabs:")),
            external_job_id=job.id,
            status=read.status,
            stage=read.stage,
            stage_label=read.stage_label,
            progress=read.progress,
            stage_progress=read.stage_progress,
            gpu_index=read.gpu_index,
            quality=read.quality,
            processing_seconds=read.timing.processing_seconds if read.timing else None,
            timing=read.timing,
            error_code=read.error_code,
            error_message=read.error_message,
            error_display_code=read.error_display_code,
            error_retryable=read.error_retryable,
            created_at=read.created_at,
            started_at=read.started_at,
            completed_at=read.completed_at,
        )

    @external_api.post(
        "/3dgs/jobs/{job_id}/cancel",
        response_model=ExternalCancelRead,
        tags=["external-3dgs"],
    )
    def cancel_platform_job(
        job_id: str,
        body: ExternalCancelRequest,
        session: SessionDep,
        authorization: Annotated[str | None, Header()] = None,
    ) -> ExternalCancelRead:
        require_external_token(authorization)
        if body.job_id != job_id:
            raise HTTPException(status_code=400, detail="body job_id does not match URL")
        external = session.get(ExternalJob, job_id)
        if external is None or external.dataset_id.startswith("4dlabs:"):
            raise HTTPException(status_code=404, detail="platform job not found")
        if external.dataset_id != str(body.dataset_id):
            raise HTTPException(status_code=409, detail="dataset_id does not match platform job")
        return request_platform_cancel(session, external, body.dataset_id, body.reason)

    @external_api.post(
        "/3dgs/mq-cancellations/{job_id}",
        response_model=ExternalCancelRead,
        tags=["external-3dgs"],
    )
    def cancel_mq_job(
        job_id: str,
        session: SessionDep,
        authorization: Annotated[str | None, Header()] = None,
    ) -> ExternalCancelRead:
        if external_token_scope(authorization) != "rocketmq":
            raise HTTPException(status_code=401, detail="invalid MQ bridge token")
        external = session.get(ExternalJob, job_id)
        if external is None or not external.dataset_id.startswith("4dlabs:"):
            raise HTTPException(status_code=404, detail="platform job not found")
        dataset_id = int(external.dataset_id.removeprefix("4dlabs:"))
        return request_platform_cancel(session, external, dataset_id, "Dataset cancelled on 4DLabs")

    def request_platform_cancel(session, external, dataset_id, raw_reason) -> ExternalCancelRead:
        job_id = external.platform_job_id
        job = session.get(Job, external.internal_job_id)
        if job is None:
            raise HTTPException(
                status_code=409,
                detail="internal reconstruction job is unavailable",
            )

        if job.status in TERMINAL_JOB_STATUSES:
            return ExternalCancelRead(
                accepted=True,
                job_id=job_id,
                dataset_id=dataset_id,
                external_job_id=job.id,
                status=job.status,
                message=f"job is already {job.status}",
            )
        if job.cancel_requested:
            return ExternalCancelRead(
                accepted=True,
                job_id=job_id,
                dataset_id=dataset_id,
                external_job_id=job.id,
                status="cancel_requested",
                message="cancellation is already in progress",
            )

        reason = " ".join(raw_reason.split())[:1000]
        job.cancel_requested = True
        # A platform-initiated cancellation is already authoritative. Scrub the
        # signed source/output URLs and callback token immediately so the Worker
        # cannot publish or callback to a Dataset that the platform deleted.
        external.request_json = None
        if job.status == "queued":
            job.status = "cancelled"
            job.stage = "cancelled"
            job.completed_at = utcnow()
            external.status = "cancelled"
            append_event(
                session,
                job,
                stage="cancelled",
                progress=job.progress,
                message=f"The platform cancelled the queued job: {reason}",
                kind="stage",
                level="warning",
            )
            if job.celery_task_id and job.celery_task_id != f"ooosplat-{job.id}":
                try:
                    from .celery_app import celery_app

                    celery_app.control.revoke(job.celery_task_id, terminate=False)
                except Exception:
                    pass
            response_status = "cancelled"
            response_message = "queued job cancelled"
        else:
            external.status = "cancel_requested"
            append_event(
                session,
                job,
                stage=job.stage,
                progress=job.progress,
                stage_progress=job.stage_progress,
                message=f"The platform requested cancellation. Stopping the reconstruction safely: {reason}",
                kind="log",
                level="warning",
            )
            response_status = "cancel_requested"
            response_message = "running job cancellation requested"
        session.commit()
        return ExternalCancelRead(
            accepted=True,
            job_id=job_id,
            dataset_id=dataset_id,
            external_job_id=job.id,
            status=response_status,
            message=response_message,
        )

    @api.post(
        "/platform/datasets/{dataset_id}/quality",
        response_model=QualitySelection,
        tags=["platform-bridge"],
    )
    def reserve_platform_quality(
        dataset_id: int,
        body: QualitySelection,
        session: SessionDep,
        authorization: Annotated[str | None, Header()] = None,
    ) -> QualitySelection:
        # The platform remains the sole dispatcher. Select first, then the App
        # calls its unchanged upload-complete endpoint. No second A100 task.
        if not selected_settings.external_integration_enabled:
            raise HTTPException(status_code=503, detail="external integration is disabled")
        if dataset_id <= 0 or not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="platform access token is required")
        try:
            with httpx.Client(
                timeout=selected_settings.external_http_timeout_seconds,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = client.get(
                    f"{selected_settings.platform_api_base_url.rstrip('/')}/datasets/{dataset_id}",
                    headers={"Authorization": authorization},
                )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail="platform is unavailable") from exc
        if not response.is_success:
            raise HTTPException(
                status_code=response.status_code, detail="platform dataset access denied"
            )
        try:
            dataset = response.json()
            if isinstance(dataset, dict) and isinstance(dataset.get("data"), dict):
                dataset = dataset["data"]
            if int(dataset["id"]) != dataset_id or dataset.get("source_type") != "three_dgs":
                raise ValueError("not the requested 3DGS dataset")
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=502, detail="invalid platform dataset") from exc
        # No upload or dispatch is performed here. No existing task can change
        # its training budget, including during an App upload retry.
        existing = session.scalar(
            select(ExternalJob).where(ExternalJob.dataset_id == str(dataset_id))
        )
        if existing is not None:
            job = session.get(Job, existing.internal_job_id)
            if job is not None and preset_quality(job.preset) == body.quality:
                return body  # upload-complete response may have been lost; safe retry
            raise HTTPException(
                status_code=409, detail="dataset already submitted; quality is immutable"
            )
        selected = session.get(PlatformQualitySelection, str(dataset_id))
        if selected is None:
            session.add(PlatformQualitySelection(dataset_id=str(dataset_id), quality=body.quality))
        else:
            selected.quality = body.quality
        session.commit()
        return body

    @api.post(
        "/platform/datasets/{dataset_id}/processing-job",
        response_model=PlatformProcessingStartRead,
        tags=["platform-bridge"],
    )
    def start_platform_processing(
        dataset_id: int,
        session: SessionDep,
        authorization: Annotated[str | None, Header()] = None,
    ) -> PlatformProcessingStartRead:
        if not selected_settings.external_integration_enabled:
            raise HTTPException(status_code=503, detail="external integration is disabled")
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="platform access token is required")
        platform_root = selected_settings.platform_api_base_url.rstrip("/")
        platform_url = f"{platform_root}/app/3dgs/datasets/{dataset_id}/processing-job"
        try:
            with httpx.Client(
                timeout=selected_settings.external_http_timeout_seconds,
                follow_redirects=False,
            ) as client:
                response = client.post(
                    platform_url,
                    headers={"Authorization": authorization, "Content-Type": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail="platform is unavailable") from exc
        if not response.is_success:
            try:
                detail = response.json()
            except ValueError:
                detail = response.text[:1000] or "platform rejected processing-job"
            raise HTTPException(status_code=response.status_code, detail=detail)
        try:
            request = ExternalJobRequest.model_validate(response.json())
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=502,
                detail="platform returned an invalid 3DGS processing-job body",
            ) from exc
        if request.dataset_id != dataset_id:
            raise HTTPException(status_code=502, detail="platform returned a different dataset_id")
        if request.result_transport != "http":
            raise HTTPException(status_code=502, detail="invalid platform result transport")
        accepted = accept_external_job(
            selected_settings,
            session,
            application.state.enqueue_job,
            request,
        )
        return PlatformProcessingStartRead(
            accepted=accepted.accepted,
            platform_job_id=request.job_id,
            external_job_id=accepted.external_job_id,
            message=accepted.message,
            error=accepted.error,
        )

    @api.get("/health/live", response_model=HealthRead, tags=["health"])
    def live() -> HealthRead:
        return HealthRead(status="ok")

    @api.get("/health/ready", response_model=HealthRead, tags=["health"])
    def ready(session: SessionDep) -> HealthRead:
        try:
            session.execute(text("SELECT 1"))
            database_status = "ok"
        except Exception as exc:
            raise HTTPException(status_code=503, detail="database unavailable") from exc
        try:
            if queue_readiness_check is not None:
                queue_readiness_check()
            elif selected_settings.stage4_enabled:
                heartbeat = json.loads(
                    (
                        selected_settings.data_root
                        / selected_settings.reconstruction_variant
                        / "heartbeat.json"
                    ).read_text()
                )
                if time.time() - heartbeat["updated"] > max(
                    30, selected_settings.stage4_poll_seconds * 3
                ):
                    raise RuntimeError("stage4 scheduler heartbeat stale")
            else:
                redis.Redis.from_url(selected_settings.redis_url).ping()
            queue_status = "ok"
        except Exception as exc:
            raise HTTPException(status_code=503, detail="queue unavailable") from exc
        return HealthRead(status="ok", database=database_status, queue=queue_status)

    @api.post("/auth/token", response_model=TokenResponse, tags=["auth"])
    def login(body: LoginRequest) -> TokenResponse:
        if not authenticate_credentials(selected_settings, body.username, body.password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid username or password",
            )
        token, expires_in = issue_access_token(selected_settings, body.username)
        return TokenResponse(access_token=token, expires_in=expires_in)

    @api.post("/uploads", response_model=UploadRead, status_code=201, tags=["uploads"])
    def create_upload(
        body: UploadCreate,
        owner: CurrentUser,
        session: SessionDep,
    ) -> UploadRead:
        if body.size_bytes > selected_settings.max_upload_bytes:
            raise HTTPException(status_code=413, detail="video exceeds upload size limit")
        extension = Path(body.filename).suffix.lower()
        if extension not in selected_settings.allowed_extensions | {".zip"}:
            raise HTTPException(status_code=415, detail="unsupported video extension")
        upload = Upload(
            id=new_id(),
            owner=owner,
            filename=body.filename,
            extension=extension,
            content_type=IMAGE_ARCHIVE_TYPE if extension == ".zip" else body.content_type,
            size_bytes=body.size_bytes,
            expected_sha256=body.sha256,
        )
        session.add(upload)
        session.commit()
        session.refresh(upload)
        return _upload_read(upload, selected_settings, include_tus=True)

    @api.get("/uploads/{upload_id}", response_model=UploadRead, tags=["uploads"])
    def get_upload(
        upload_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> UploadRead:
        upload = session.get(Upload, upload_id)
        if upload is None or upload.owner != owner:
            raise HTTPException(status_code=404, detail="upload not found")
        return _upload_read(upload, selected_settings)

    @api.post("/admin/image-datasets", response_model=UploadRead, status_code=201, tags=["admin"])
    def import_image_dataset(
        body: ImageDatasetImport, owner: CurrentUser, session: SessionDep
    ) -> UploadRead:
        if not hmac.compare_digest(owner, selected_settings.admin_username):
            raise HTTPException(status_code=403, detail="administrator access required")
        root = selected_settings.image_dataset_import_root
        if root is None:
            raise HTTPException(status_code=403, detail="image dataset import is disabled")
        upload_id = new_id()
        destination = selected_settings.upload_dir / upload_id
        try:
            metadata = snapshot_images(
                root, body.relative_path, destination, selected_settings.max_upload_bytes
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(
                status_code=422, detail="invalid image dataset: " + str(exc)
            ) from exc
        upload = Upload(
            id=upload_id,
            owner=owner,
            filename=body.name.strip(),
            extension=".images",
            content_type=IMAGE_DATASET_TYPE,
            size_bytes=metadata["size_bytes"],
            received_bytes=metadata["size_bytes"],
            actual_sha256=metadata["sha256"],
            storage_path=str(destination),
            probe_json=json.dumps(metadata),
            status="ready",
            completed_at=utcnow(),
        )
        try:
            session.add(upload)
            session.commit()
            session.refresh(upload)
        except Exception:
            session.rollback()
            shutil.rmtree(destination)
            raise
        return _upload_read(upload, selected_settings)

    @api.post("/uploads/{upload_id}/complete", response_model=UploadRead, tags=["uploads"])
    def complete_upload(
        upload_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> UploadRead:
        upload = session.get(Upload, upload_id)
        if upload is None or upload.owner != owner:
            raise HTTPException(status_code=404, detail="upload not found")
        if upload.status == "ready":
            return _upload_read(upload, selected_settings)
        if upload.status not in {"uploading", "uploaded"}:
            raise HTTPException(status_code=409, detail=f"upload is {upload.status}")
        candidate = (selected_settings.upload_dir / upload.id).resolve()
        root = selected_settings.upload_dir.resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            raise HTTPException(status_code=409, detail="uploaded data is not complete")
        actual_size = candidate.stat().st_size
        if actual_size != upload.size_bytes:
            upload.received_bytes = actual_size
            session.commit()
            raise HTTPException(status_code=409, detail="uploaded size does not match reservation")
        try:
            digest = sha256_file(candidate)
            if upload.expected_sha256 and digest != upload.expected_sha256:
                raise ValueError("uploaded SHA-256 does not match reservation")
            if upload.extension == ".zip":
                destination = root / f"{upload.id}.images"
                probe = extract_image_archive(
                    candidate, destination, selected_settings.max_upload_bytes
                )
            else:
                probe = probe_video(candidate, selected_settings.ffprobe_bin)
        except (ValueError, OSError, zipfile.BadZipFile) as exc:
            upload.status = "failed"
            upload.error_message = str(exc)[:2000]
            session.commit()
            raise HTTPException(status_code=422, detail=reconstruction_error(
                "INPUT_ARCHIVE_INVALID" if upload.content_type == IMAGE_DATASET_TYPE else "INPUT_VIDEO_INVALID"
            )["message"]) from exc
        upload.status = "ready"
        upload.storage_path = str(candidate)
        if upload.extension == ".zip":
            upload.storage_path = str(destination)
            upload.content_type = IMAGE_DATASET_TYPE
        upload.received_bytes = actual_size
        upload.actual_sha256 = digest
        upload.probe_json = json.dumps(probe, ensure_ascii=False, sort_keys=True)
        upload.error_message = None
        upload.completed_at = utcnow()
        session.commit()
        session.refresh(upload)
        return _upload_read(upload, selected_settings)

    def queue_job(session: Session, job: Job) -> Job:
        session.add(job)
        if selected_settings.stage4_enabled:
            from .stage4_admission import record_admission

            if selected_settings.pin_pipeline_on_admission:
                from .stage4_plan import create_plan

                upload = session.get(Upload, job.upload_id)
                if upload is None:
                    raise HTTPException(status_code=409, detail="job upload is missing")
                # Freeze this release BEFORE the durable outbox becomes visible
                # to a coordinator. Ordinary admissions keep their old behavior.
                create_plan(selected_settings, job, upload)
            record_admission(session, job)
        append_event(
            session,
            job,
            stage="queued",
            progress=0.0,
            stage_progress=0.0,
            message="The job entered the GPU queue",
            kind="stage",
        )
        session.commit()
        if selected_settings.stage4_enabled:
            session.refresh(job)
            return job
        try:
            task_id = application.state.enqueue_job(job.id)
        except Exception as exc:
            job.status = "failed"
            job.error_code = "queue_unavailable"
            job.error_message = "GPU queue is temporarily unavailable"
            append_event(
                session,
                job,
                stage="failed",
                progress=job.progress,
                message=job.error_message,
                kind="stage",
                level="error",
            )
            session.commit()
            raise HTTPException(status_code=503, detail=job.error_message) from exc
        job.celery_task_id = task_id
        session.commit()
        session.refresh(job)
        return job

    @api.post("/jobs", response_model=JobRead, status_code=202, tags=["jobs"])
    def create_job(
        body: JobCreate,
        owner: CurrentUser,
        session: SessionDep,
    ) -> JobRead:
        upload = session.get(Upload, body.upload_id)
        if upload is None or upload.owner != owner:
            raise HTTPException(status_code=404, detail="upload not found")
        if upload.status != "ready":
            raise HTTPException(status_code=409, detail="upload has not been validated")
        if upload.content_type == IMAGE_DATASET_TYPE and body.orientation != "auto":
            raise HTTPException(
                status_code=422, detail="image datasets require automatic orientation"
            )
        job = queue_job(
            session,
            Job(
                id=new_id(),
                owner=owner,
                upload_id=upload.id,
                preset=quality_preset(body.quality),
                orientation=body.orientation.value,
            ),
        )
        job.artifacts = []
        return job_reads([job])[0]

    @api.get("/jobs", response_model=list[JobRead], tags=["jobs"])
    def list_jobs(
        owner: CurrentUser,
        session: SessionDep,
    ) -> list[JobRead]:
        jobs = session.scalars(
            select(Job)
            .where(Job.owner == owner)
            .options(selectinload(Job.artifacts))
            .order_by(Job.created_at.desc())
            .limit(100)
        ).all()
        return job_reads(jobs)

    @api.get("/admin/jobs", response_model=list[AdminJobRead], tags=["admin"])
    def list_all_jobs(
        owner: CurrentUser,
        session: SessionDep,
    ) -> list[AdminJobRead]:
        if not hmac.compare_digest(owner, selected_settings.admin_username):
            raise HTTPException(status_code=403, detail="administrator access required")
        jobs = session.scalars(
            select(Job)
            .options(selectinload(Job.artifacts), selectinload(Job.external_job))
            .order_by(Job.created_at.desc())
            .limit(200)
        ).all()
        return job_reads(jobs, admin=True)

    @api.get("/jobs/{job_id}", response_model=JobRead, tags=["jobs"])
    def get_job(
        job_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> JobRead:
        return job_reads([_owned_job(session, job_id, owner)])[0]

    def rendered_image_source(
        job_id: str,
        owner: str,
        session: Session,
    ) -> tuple[list[dict], float, Path]:
        job = _owned_job(session, job_id, owner)
        if job.status != "completed":
            raise HTTPException(
                status_code=409,
                detail="rendered images are available after completion",
            )
        if job.upload.content_type != IMAGE_DATASET_TYPE:
            raise HTTPException(status_code=409, detail="this job was submitted as video")
        if session.scalar(select(ExternalJob).where(ExternalJob.internal_job_id == job.id)):
            raise HTTPException(status_code=409, detail="platform job result is not stored locally")
        jobs_root = selected_settings.jobs_dir.resolve()
        job_root = _safe_child(
            Path(job.project_path) if job.project_path else jobs_root / job.id,
            jobs_root,
            "job",
        )
        metadata = _safe_child(
            job_root / "results/trajectory_color.json",
            jobs_root,
            "preview metadata",
        )
        video = _safe_child(job_root / "results/trajectory_color.mp4", jobs_root, "preview video")
        # A complete image-dataset trajectory can contain up to 10,000 entries;
        # the prior 2 MiB cap rejected otherwise valid full previews.
        if (
            not metadata.is_file()
            or not video.is_file()
            or metadata.stat().st_size > 16 * 1024 * 1024
        ):
            raise HTTPException(status_code=404, detail="rendered image preview is unavailable")
        try:
            payload = json.loads(metadata.read_text(encoding="utf-8"))
            frames = payload["frames"]
            fps = float(payload["fps"])
            if (
                not isinstance(frames, list)
                or not 1 <= len(frames) <= 10000
                or not math.isfinite(fps)
                or fps <= 0
            ):
                raise ValueError("invalid frame inventory")
            for frame in frames:
                if (
                    not isinstance(frame, dict)
                    or not isinstance(frame.get("image_name"), str)
                    or type(frame.get("encoded_frame_count")) is not int
                    or frame["encoded_frame_count"] < 1
                ):
                    raise ValueError("invalid frame entry")
            if sum(frame["encoded_frame_count"] for frame in frames) != payload["encoded_frames"]:
                raise ValueError("frame count mismatch")
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=409,
                detail="rendered image metadata is invalid",
            ) from exc
        return frames, fps, video

    @api.get("/jobs/{job_id}/rendered-images", response_model=RenderedImagesRead, tags=["jobs"])
    def list_rendered_images(
        job_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> RenderedImagesRead:
        frames, _, _ = rendered_image_source(job_id, owner, session)
        return RenderedImagesRead(count=len(frames))

    @api.get(
        "/jobs/{job_id}/rendered-images/{index}",
        response_model=RenderedImageRead,
        tags=["jobs"],
    )
    def get_rendered_image(
        job_id: str,
        index: int,
        owner: CurrentUser,
        session: SessionDep,
    ) -> RenderedImageRead:
        frames, fps, video = rendered_image_source(job_id, owner, session)
        if not 0 <= index < len(frames):
            raise HTTPException(status_code=404, detail="rendered image index is out of range")
        first_frame = sum(frame["encoded_frame_count"] for frame in frames[:index])
        middle_frame = first_frame + (frames[index]["encoded_frame_count"] - 1) / 2
        timestamp = middle_frame / fps
        try:
            result = subprocess.run(
                [
                    selected_settings.ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{timestamp:.6f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "-q:v",
                    "3",
                    "pipe:1",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            if not result.stdout.startswith(b"\xff\xd8") or len(result.stdout) > 5 * 1024 * 1024:
                raise ValueError("rendered image is empty or too large")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise HTTPException(status_code=500, detail="unable to load rendered image") from exc
        return RenderedImageRead(
            index=index,
            count=len(frames),
            image_name=frames[index]["image_name"],
            data_url="data:image/jpeg;base64," + base64.b64encode(result.stdout).decode("ascii"),
        )

    @api.post(
        "/jobs/{job_id}/thumbnail/access",
        response_model=ArtifactAccessRead,
        tags=["jobs"],
    )
    def create_job_thumbnail_access(
        job_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> ArtifactAccessRead:
        job = _owned_job(session, job_id, owner)
        if job.status != "completed":
            raise HTTPException(status_code=409, detail="thumbnail is available after completion")
        if session.scalar(select(ExternalJob).where(ExternalJob.internal_job_id == job.id)):
            raise HTTPException(status_code=409, detail="platform job source is not stored locally")

        artifact = next((item for item in job.artifacts if item.kind == "source_thumbnail"), None)
        if artifact is None or not Path(artifact.path).is_file():
            jobs_root = selected_settings.jobs_dir.resolve()
            job_root = _safe_child(
                Path(job.project_path) if job.project_path else jobs_root / job.id,
                jobs_root,
                "job",
            )
            source_dir = _safe_child(job_root / "source", jobs_root, "source video")
            image_input = job.upload.content_type == IMAGE_DATASET_TYPE
            if image_input:
                source = next(
                    (
                        item
                        for item in sorted((source_dir / "input.images").glob("*"))
                        if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES
                    ),
                    None,
                )
            else:
                source = next(
                    (item for item in sorted(source_dir.glob("input.*")) if item.is_file()),
                    None,
                )
            if source is None:
                raise HTTPException(status_code=404, detail="source video is unavailable")
            source = _safe_child(source, jobs_root, "source video")

            output_dir = _safe_child(job_root / "results", jobs_root, "thumbnail")
            output_dir.mkdir(parents=True, exist_ok=True)
            thumbnail = output_dir / "source-thumbnail.jpg"
            temporary = output_dir / f".source-thumbnail-{new_id()}.jpg"
            upload = session.get(Upload, job.upload_id)
            duration = 0.0
            if upload is not None and upload.probe_json:
                try:
                    duration = float(json.loads(upload.probe_json).get("duration_seconds") or 0.0)
                except (TypeError, ValueError, json.JSONDecodeError):
                    duration = 0.0
            timestamp = min(2.0, max(0.0, duration * 0.1))
            try:
                subprocess.run(
                    [
                        selected_settings.ffmpeg_bin,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        # Still images have no video seek timeline. On real JPEG
                        # inputs even -ss 0 can return success with no frame.
                        *([] if image_input else ["-ss", f"{timestamp:.3f}"]),
                        "-i",
                        str(source),
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale=640:-2:force_original_aspect_ratio=decrease",
                        "-q:v",
                        "3",
                        "-y",
                        str(temporary),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=60,
                )
                if not temporary.is_file() or temporary.stat().st_size == 0:
                    raise RuntimeError("ffmpeg did not produce a thumbnail")
                os.replace(temporary, thumbnail)
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                temporary.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=500,
                    detail="unable to create video thumbnail",
                ) from exc

            artifact = add_artifact(
                session,
                job,
                kind="source_thumbnail",
                filename=thumbnail.name,
                path=str(thumbnail),
                content_type="image/jpeg",
                size_bytes=thumbnail.stat().st_size,
                sha256=sha256_file(thumbnail),
            )
            session.commit()
        return _artifact_access_read(selected_settings, owner, artifact)

    @api.get("/jobs/{job_id}/event-log", response_model=list[EventRead], tags=["jobs"])
    def get_event_log(
        job_id: str,
        owner: CurrentUser,
        session: SessionDep,
        after: int = Query(default=0, ge=0),
    ) -> list[EventRead]:
        job = _owned_job(session, job_id, owner)
        return [_public_event(event, job) for event in
            session.scalars(
                select(JobEvent)
                .where(JobEvent.job_id == job_id, JobEvent.sequence > after)
                .order_by(JobEvent.sequence)
                .limit(1000)
            ).all()
        ]

    @api.get("/jobs/{job_id}/events", tags=["jobs"])
    async def stream_events(
        job_id: str,
        request: Request,
        owner: CurrentUser,
        session: SessionDep,
        after: int = Query(default=0, ge=0),
    ) -> StreamingResponse:
        _owned_job(session, job_id, owner)

        async def generate() -> AsyncIterator[str]:
            cursor = after
            heartbeat = 0
            while not await request.is_disconnected():
                with session_factory() as event_session:
                    events = event_session.scalars(
                        select(JobEvent)
                        .where(JobEvent.job_id == job_id, JobEvent.sequence > cursor)
                        .order_by(JobEvent.sequence)
                        .limit(200)
                    ).all()
                    current = event_session.get(Job, job_id)
                    for event in events:
                        cursor = event.sequence
                        payload = _public_event(event, current).model_dump_json()
                        yield f"id: {event.sequence}\nevent: {event.kind}\ndata: {payload}\n\n"
                    if current is None or (current.status in TERMINAL_JOB_STATUSES and not events):
                        break
                heartbeat += 1
                if heartbeat % 15 == 0:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @api.post("/jobs/{job_id}/cancel", response_model=JobRead, tags=["jobs"])
    def cancel_job(
        job_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> JobRead:
        job = _owned_job(session, job_id, owner)
        if job.status in TERMINAL_JOB_STATUSES:
            return job_reads([job])[0]
        job.cancel_requested = True
        if job.status == "queued":
            job.status = "cancelled"
            job.stage = "cancelled"
            job.completed_at = utcnow()
            append_event(
                session,
                job,
                stage="cancelled",
                progress=job.progress,
                message="The queued job was cancelled",
                kind="stage",
                level="warning",
            )
            if job.celery_task_id and job.celery_task_id != f"ooosplat-{job.id}":
                try:
                    from .celery_app import celery_app

                    celery_app.control.revoke(job.celery_task_id, terminate=False)
                except Exception:
                    # The persistent cancelled state is authoritative. A worker that
                    # receives this task later observes it and exits without training.
                    pass
        else:
            append_event(
                session,
                job,
                stage=job.stage,
                progress=job.progress,
                stage_progress=job.stage_progress,
                message="Cancellation requested. Stopping reconstruction safely.",
                kind="log",
                level="warning",
            )
        session.commit()
        return job_reads([job])[0]

    @api.post("/jobs/{job_id}/retry", response_model=JobRead, status_code=202, tags=["jobs"])
    def retry_job(
        job_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> JobRead:
        original = _owned_job(session, job_id, owner)
        if original.status not in {"failed", "cancelled"}:
            raise HTTPException(status_code=409, detail="only failed or cancelled jobs can retry")
        job = queue_job(
            session,
            Job(
                id=new_id(),
                owner=owner,
                upload_id=original.upload_id,
                retry_of_job_id=original.id,
                preset=original.preset,
                orientation=original.orientation,
            ),
        )
        job.artifacts = []
        return job_reads([job])[0]

    @api.delete("/jobs/{job_id}", response_model=JobDeleteRead, tags=["jobs"])
    def delete_job_data(
        job_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> JobDeleteRead:
        selected = session.scalar(
            select(Job)
            .where(Job.id == job_id)
            .options(selectinload(Job.artifacts), selectinload(Job.external_job))
        )
        if selected is None:
            raise HTTPException(status_code=404, detail="job not found")
        is_platform_job = selected.external_job is not None
        is_admin = hmac.compare_digest(owner, selected_settings.admin_username)
        if selected.owner != owner and not (is_platform_job and is_admin):
            raise HTTPException(status_code=404, detail="job not found")
        upload = session.get(Upload, selected.upload_id)
        if upload is None or upload.owner != selected.owner:
            raise HTTPException(status_code=404, detail="upload not found")
        upload_id = upload.id

        jobs = list(
            session.scalars(
                select(Job)
                .where(Job.upload_id == upload.id)
                .options(selectinload(Job.artifacts), selectinload(Job.external_job))
            ).all()
        )
        if any(job.owner != selected.owner for job in jobs):
            raise HTTPException(status_code=403, detail="upload ownership is inconsistent")
        if any(job.status not in TERMINAL_JOB_STATUSES for job in jobs):
            raise HTTPException(
                status_code=409,
                detail="cancel and finish all jobs for this upload before deletion",
            )

        jobs_root = selected_settings.jobs_dir.resolve()
        uploads_root = selected_settings.upload_dir.resolve()
        paths: list[Path] = []
        for job in jobs:
            path = Path(job.project_path) if job.project_path else jobs_root / job.id
            paths.append(_safe_child(path, jobs_root, "job"))
        if upload.storage_path:
            paths.append(_safe_child(Path(upload.storage_path), uploads_root, "upload"))
        for candidate in (uploads_root / upload.id, uploads_root / f"{upload.id}.info"):
            paths.append(_safe_child(candidate, uploads_root, "upload"))

        unique_paths: list[Path] = []
        seen_paths: set[Path] = set()
        for path in paths:
            if path not in seen_paths:
                seen_paths.add(path)
                unique_paths.append(path)
        freed_bytes = sum(_logical_size(path) for path in unique_paths)

        trash_parent = selected_settings.data_root.resolve() / ".delete-trash"
        trash_root = _safe_child(trash_parent / new_id(), selected_settings.data_root, "trash")
        trash_root.mkdir(parents=True, exist_ok=False)
        moved: list[tuple[Path, Path]] = []
        try:
            for index, original in enumerate(unique_paths):
                if not original.exists() and not original.is_symlink():
                    continue
                destination = trash_root / f"{index:04d}-{original.name}"
                os.replace(original, destination)
                moved.append((destination, original))

            deleted_job_ids = sorted(job.id for job in jobs)
            for job in jobs:
                job.retry_of_job_id = None
            session.flush()
            for job in jobs:
                session.delete(job)
            session.flush()
            session.delete(upload)
            session.commit()
        except Exception:
            session.rollback()
            for temporary, original in reversed(moved):
                if temporary.exists() or temporary.is_symlink():
                    original.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(temporary, original)
            shutil.rmtree(trash_root, ignore_errors=True)
            raise

        cleanup_pending = False
        try:
            shutil.rmtree(trash_root)
        except OSError:
            cleanup_pending = True
        return JobDeleteRead(
            deleted_job_ids=deleted_job_ids,
            deleted_upload_id=upload_id,
            freed_bytes=freed_bytes,
            storage_cleanup_pending=cleanup_pending,
        )

    @api.get("/artifacts/{artifact_id}/download", tags=["artifacts"])
    def download_artifact(
        artifact_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> FileResponse:
        artifact = session.scalar(
            select(Artifact).join(Job).where(Artifact.id == artifact_id, Job.owner == owner)
        )
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        path = Path(artifact.path).resolve()
        jobs_root = selected_settings.jobs_dir.resolve()
        if not path.is_relative_to(jobs_root) or not path.is_file():
            raise HTTPException(status_code=404, detail="artifact file is unavailable")
        disposition = (
            "inline"
            if artifact.kind in {"mobile_sog", "preview_video", "preview_ppisp", "source_thumbnail"}
            else "attachment"
        )
        headers = {"Content-Disposition": f'{disposition}; filename="{artifact.filename}"'}
        return FileResponse(
            path,
            media_type=artifact.content_type or mimetypes.guess_type(path.name)[0],
            filename=None,
            headers=headers,
        )

    @api.post(
        "/artifacts/{artifact_id}/access",
        response_model=ArtifactAccessRead,
        tags=["artifacts"],
    )
    def create_artifact_access(
        artifact_id: str,
        owner: CurrentUser,
        session: SessionDep,
    ) -> ArtifactAccessRead:
        artifact = session.scalar(
            select(Artifact).join(Job).where(Artifact.id == artifact_id, Job.owner == owner)
        )
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return _artifact_access_read(selected_settings, owner, artifact)

    @api.get(
        "/artifacts/{artifact_id}/content/{filename}",
        tags=["artifacts"],
        include_in_schema=False,
    )
    def view_artifact(
        artifact_id: str,
        filename: str,
        session: SessionDep,
        ticket: str = Query(..., min_length=1),
    ) -> FileResponse:
        try:
            owner = decode_artifact_ticket(selected_settings, ticket, artifact_id)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        artifact = session.scalar(
            select(Artifact).join(Job).where(Artifact.id == artifact_id, Job.owner == owner)
        )
        if artifact is None or artifact.filename != filename:
            raise HTTPException(status_code=404, detail="artifact not found")
        path = Path(artifact.path).resolve()
        if not path.is_relative_to(selected_settings.jobs_dir.resolve()) or not path.is_file():
            raise HTTPException(status_code=404, detail="artifact file is unavailable")
        return FileResponse(
            path,
            media_type=artifact.content_type,
            headers={
                "Content-Disposition": f'inline; filename="{artifact.filename}"',
                "Cache-Control": "private, max-age=300",
                "Referrer-Policy": "no-referrer",
            },
        )

    application.include_router(api)
    application.include_router(external_api)
    application.include_router(tus_hooks_router)
    if selected_settings.mobile_cloud_web_enabled:
        application.include_router(cloud_web_router(selected_settings.platform_api_base_url))
    if selected_settings.mobile_web_dir is not None:
        mobile_web_dir = selected_settings.mobile_web_dir.resolve()
        if not (mobile_web_dir / "index.html").is_file():
            raise RuntimeError(f"mobile web bundle is missing: {mobile_web_dir / 'index.html'}")
        application.mount(
            "/app", AppStaticFiles(directory=mobile_web_dir, html=True), name="mobile-app"
        )
    return application


app = create_app()


def run() -> None:
    settings = get_settings()
    uvicorn.run("gsplat_service.api:app", host=settings.host, port=settings.port, reload=False)
