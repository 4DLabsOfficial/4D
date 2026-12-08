from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .image_datasets import (
    IMAGE_DATASET_TYPE,
    MIN_NEW_RECONSTRUCTION_PHOTOS,
    TooFewPhotosError,
    extract_image_archive,
)
from .job_timing import read_job_timings
from .media import probe_video
from .models import ExternalJob, Job, JobEvent, PlatformQualitySelection, Upload, utcnow
from .ooosplat_quality import quality_preset
from .publication_recovery import write_manifest
from .public_errors import reconstruction_error
from .repository import append_event, new_id
from .result_summary import load_summary, reconstruction_result
from .schemas import ExternalAcceptRead, ExternalInput, ExternalJobRequest, ExternalTicketInput
from .source_download import DownloadPolicy, SourceDownloadError, download_verified
from .source_tickets import SourceTicketError, download_ticketed
from .stage4_process import write_json

ALGORITHM_VERSION = "worldmirror2-chunks-colmap42-sim3-gsplat-default-sh3-multigpu"
OUTPUT_SPECS = {
    "gaussian_ply": ("3dgs/model.ply", "application/octet-stream"),
    "gaussian_sog": ("3dgs/model.sog", "application/octet-stream"),
    "preview_video": ("3dgs/model.mp4", "video/mp4"),
}
OUTPUT_ROLE_ALIASES = {"preview_mp4": "preview_video"}
LOG = logging.getLogger(__name__)


class ExternalProtocolError(RuntimeError):
    def __init__(self, message: str, code: str = "INTERNAL_ERROR", *, http_status=None) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


class ExternalCallbackDeliveryError(ExternalProtocolError):
    """The terminal payload is persisted but the platform could not be reached."""


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _validate_url(settings: Settings, value: str, label: str) -> None:
    parsed = urlparse(value)
    # The current public orchestrator is an HTTP-only integration endpoint and
    # HyperData may return HTTP source, upload and callback URLs during joint
    # testing.  Keep absolute-URL validation, but allow both web schemes.  The
    # production deployment guide still requires HTTPS before launch.
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ExternalProtocolError(
            f"{label} must be an absolute HTTP or HTTPS URL", "INVALID_INPUT"
        )


def validate_external_request(
    settings: Settings, request: ExternalJobRequest, *, source_already_admitted: bool = False
) -> None:
    if not settings.external_integration_enabled:
        raise ExternalProtocolError("external integration is disabled", "INTERNAL_ERROR")
    if request.expires_at is not None and _utc(request.expires_at) <= datetime.now(timezone.utc):
        raise ExternalProtocolError("job has already expired", "INVALID_INPUT")
    if request.result_transport == "rocketmq" and (
        request.recapture is not None or request.dataset_id <= 0
    ):
        raise ExternalProtocolError("MQ accepts new reconstruction jobs only", "INVALID_INPUT")
    if request.recapture is not None:
        from .recapture_cache import validate_selection

        if request.dataset_id == request.recapture.source_dataset_id:
            raise ExternalProtocolError(
                "recapture must use a new output dataset ID", "INVALID_INPUT"
            )
        if request.algorithm.quality != "balanced":
            raise ExternalProtocolError(
                "recapture currently uses balanced 15000 steps", "INVALID_INPUT"
            )
        if not source_already_admitted:
            try:
                validate_selection(settings, request.recapture)
            except (OSError, ValueError, KeyError) as error:
                raise ExternalProtocolError(
                    "use the original dataset's retained source; "
                    "recapture results cannot be used as a baseline",
                    "INVALID_INPUT",
                ) from error
    image_input = request.source_format == "image_zip"
    role, content_type, suffix = (
        ("source_images_archive", "application/zip", ".zip")
        if image_input
        else ("source_video", "video/mp4", ".mp4")
    )
    if len(request.input.files) != 1:
        raise ExternalProtocolError(f"exactly one {role} is required", "INVALID_INPUT")
    source = request.input.files[0]
    if (
        source.role != role
        or not source.required
        or source.content_type.lower() != content_type
        or not source.relative_path.lower().endswith(suffix)
    ):
        raise ExternalProtocolError(f"{role} descriptor is invalid", "INVALID_INPUT")
    if source.file_size > settings.max_upload_bytes:
        raise ExternalProtocolError("source file exceeds upload size limit", "INVALID_INPUT")
    if request.upload.method.upper() != "POST" or request.callback.method.upper() != "POST":
        raise ExternalProtocolError("upload and callback methods must be POST", "INVALID_INPUT")
    if isinstance(request.input, ExternalInput):
        if source.method.upper() != "GET":
            raise ExternalProtocolError(f"{role} descriptor is invalid", "INVALID_INPUT")
        _validate_url(settings, source.url, f"{role}.url")
    _validate_url(settings, request.upload.url, "upload.url")
    _validate_url(settings, request.callback.url, "callback.url")
    if request.result_transport == "rocketmq":
        sink = urlparse(request.callback.url)
        if (sink.scheme != "http" or sink.hostname != "127.0.0.1" or sink.username is not None
                or not sink.port or sink.path != f"/result/{request.job_id}" or sink.query
                or sink.fragment):
            raise ExternalProtocolError("MQ results require a loopback result sink", "INVALID_INPUT")
    if isinstance(request.input, ExternalTicketInput) and (
        request.result_transport != "rocketmq" or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", request.job_id)
    ):
        raise ExternalProtocolError("source tickets require a valid RocketMQ job", "INVALID_INPUT")


def accept_external_job(
    settings: Settings,
    session: Session,
    enqueue_job: Callable[[str], str],
    request: ExternalJobRequest,
) -> ExternalAcceptRead:
    # Serialize source validation + durable admission with baseline promotion
    # and cleanup. A request validated against old cache cannot race its deletion
    # before its queued Job row becomes visible to retention's active-job guard.
    from .recapture_cache import lock

    guard = (
        lock(settings)
        if request.recapture is not None and settings.recapture_enabled
        else nullcontext()
    )
    with guard:
        return _accept_external_job(settings, session, enqueue_job, request)


def _accept_external_job(settings, session, enqueue_job, request) -> ExternalAcceptRead:
    existing = session.get(ExternalJob, request.job_id)
    if existing is not None and existing.dataset_id != request.dataset_key:
        return ExternalAcceptRead(
            accepted=False,
            error=reconstruction_error("INVALID_INPUT"),
        )
    try:
        validate_external_request(
            settings,
            request,
            source_already_admitted=existing is not None and request.recapture is not None,
        )
    except ExternalProtocolError as exc:
        return ExternalAcceptRead(
            accepted=False,
            error=reconstruction_error(exc.code),
        )

    if existing is not None:
        return ExternalAcceptRead(
            accepted=True,
            external_job_id=existing.internal_job_id,
            message="job already accepted",
        )

    selection = session.get(PlatformQualitySelection, request.dataset_key)
    if selection is not None:
        if (
            "quality" in request.algorithm.model_fields_set
            and request.algorithm.quality != selection.quality
        ):
            return ExternalAcceptRead(
                accepted=False,
                error=reconstruction_error("INVALID_INPUT"),
            )
        # Store the effective choice in the durable request as well as Job.
        request = request.model_copy(
            update={
                "algorithm": request.algorithm.model_copy(update={"quality": selection.quality}),
            }
        )
    source = request.input.files[0]
    image_input = request.source_format == "image_zip"
    upload = Upload(
        id=new_id(),
        owner=f"platform:{request.dataset_key}",
        filename=Path(source.relative_path).name,
        extension=".zip" if image_input else ".mp4",
        # Classify queued cloud image jobs just like validated local datasets.
        # The archive itself is downloaded into the job-owned workspace later.
        content_type=IMAGE_DATASET_TYPE if image_input else "video/mp4",
        size_bytes=source.file_size,
        received_bytes=0,
        status="remote",
    )
    job = Job(
        id=new_id(),
        owner=f"platform:{request.dataset_key}",
        upload_id=upload.id,
        preset=quality_preset(request.algorithm.quality),
        orientation="auto",
    )
    external = ExternalJob(
        platform_job_id=request.job_id,
        internal_job_id=job.id,
        dataset_id=request.dataset_key,
        dataset_name=request.dataset_name,
        request_json=request.model_dump_json(),
        status="accepted",
    )
    session.add_all([upload, job, external])
    if settings.stage4_enabled:
        from .stage4_admission import record_admission

        record_admission(session, job)
        external.status = "queued"
    append_event(
        session,
        job,
        stage="queued",
        progress=0.0,
        stage_progress=0.0,
        message="Platform job entered the GPU queue",
        kind="stage",
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = session.get(ExternalJob, request.job_id)
        if existing is None:
            raise
        if existing.dataset_id != request.dataset_key:
            return ExternalAcceptRead(accepted=False, error=reconstruction_error("INVALID_INPUT"))
        return ExternalAcceptRead(
            accepted=True,
            external_job_id=existing.internal_job_id,
            message="job already accepted",
        )

    if settings.stage4_enabled:
        return ExternalAcceptRead(accepted=True, external_job_id=job.id, message="job accepted")

    try:
        task_id = enqueue_job(job.id)
    except Exception:
        job.status = "failed"
        job.stage = "failed"
        job.error_code = "queue_unavailable"
        job.error_message = "GPU queue is temporarily unavailable"
        job.completed_at = utcnow()
        external.status = "failed"
        session.commit()
        return ExternalAcceptRead(
            accepted=False,
            error={**reconstruction_error("QUEUE_UNAVAILABLE"), "code": "INTERNAL_ERROR"},
        )
    job.celery_task_id = task_id
    external.status = "queued"
    session.commit()
    return ExternalAcceptRead(
        accepted=True,
        external_job_id=job.id,
        message="job accepted",
    )


def _md5_file(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_stream(path: Path) -> Iterator[bytes]:
    with path.open("rb") as stream:
        while chunk := stream.read(8 * 1024 * 1024):
            yield chunk


def _response_json(response: httpx.Response, label: str) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError as exc:
        raise ExternalProtocolError(
            f"{label} returned invalid JSON", "OUTPUT_UPLOAD_FAILED"
        ) from exc
    if not isinstance(body, dict):
        raise ExternalProtocolError(
            f"{label} returned a non-object JSON body", "OUTPUT_UPLOAD_FAILED"
        )
    return body


def _extract_number(value: Any, keys: tuple[str, ...]) -> int:
    if isinstance(value, dict):
        for key in keys:
            candidate = value.get(key)
            if isinstance(candidate, (int, float)):
                return int(candidate)
        for child in value.values():
            result = _extract_number(child, keys)
            if result:
                return result
    if isinstance(value, list):
        for child in value:
            result = _extract_number(child, keys)
            if result:
                return result
    return 0


class ExternalJobIO:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session]) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.timeout = httpx.Timeout(
            connect=30.0,
            read=float(settings.external_http_timeout_seconds),
            write=float(settings.external_http_timeout_seconds),
            pool=30.0,
        )

    def request_for_job(self, internal_job_id: str) -> ExternalJobRequest | None:
        with self.session_factory() as session:
            external = session.scalar(
                select(ExternalJob).where(ExternalJob.internal_job_id == internal_job_id)
            )
            if external is None:
                return None
            if not external.request_json:
                raise ExternalProtocolError("external job credentials were already scrubbed")
            return ExternalJobRequest.model_validate_json(external.request_json)

    def set_status(self, internal_job_id: str, status: str) -> None:
        with self.session_factory() as session:
            external = session.scalar(
                select(ExternalJob).where(ExternalJob.internal_job_id == internal_job_id)
            )
            if external is not None:
                external.status = status
                session.commit()

    def _download_request(self, internal_job_id: str) -> ExternalJobRequest:
        request = self.request_for_job(internal_job_id)
        if request is None:
            raise ExternalProtocolError("external job state is missing", "INVALID_INPUT")
        if request.expires_at is not None and _utc(request.expires_at) <= datetime.now(timezone.utc):
            raise ExternalProtocolError("source URL has expired", "INPUT_DOWNLOAD_FAILED")
        return request

    def _download_file(
        self,
        internal_job_id: str,
        request: ExternalJobRequest,
        destination: Path,
    ) -> str:
        """Stream and verify either input without trusting its signed URL's body."""
        source = request.input.files[0]
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.set_status(internal_job_id, "downloading")
        last_report = 0.0

        def report_progress(received: int, total: int) -> None:
            nonlocal last_report
            now = time.monotonic()
            if now - last_report < 15 and received != total:
                return
            last_report = now
            with self.session_factory() as session:
                job = session.get(Job, internal_job_id)
                if job is None or job.cancel_requested or job.status == "cancelled":
                    # Import at call time: pipeline imports ExternalJobIO itself.
                    from .pipeline import JobCancelled

                    raise JobCancelled("job cancelled during source download")
                if job is not None:
                    append_event(
                        session,
                        job,
                        stage=job.stage,
                        progress=job.progress,
                        message=f"Downloading source file: {received}/{total} bytes ({received / total:.1%})",
                        kind="log",
                    )
                    session.commit()

        try:
            if source.file_size > self.settings.max_upload_bytes:
                raise ExternalProtocolError(
                    "source file exceeds upload size limit", "INPUT_DOWNLOAD_FAILED"
                )
            def checkpoint():
                with self.session_factory() as session:
                    job = session.get(Job, internal_job_id)
                    if job is None or job.cancel_requested or job.status == "cancelled":
                        from .pipeline import JobCancelled
                        raise JobCancelled("job cancelled during source preparation")

            def transfer():
                with httpx.Client(
                    timeout=self.timeout, follow_redirects=False, trust_env=False
                ) as client:
                    if isinstance(request.input, ExternalTicketInput):
                        with httpx.Client(
                            timeout=self.timeout, follow_redirects=False, trust_env=False
                        ) as tickets:
                            return download_ticketed(
                                tickets,
                                client,
                                job_id=request.job_id,
                                token=request.input.token,
                                source=source,
                                origins=frozenset(self.settings.mq_ticket_oss_origins.split()),
                                destination=destination,
                                attempts=self.settings.external_download_attempts,
                                deadline_seconds=self.settings.external_download_deadline_seconds,
                                progress=report_progress,
                                checkpoint=checkpoint,
                            )
                    return download_verified(
                        client,
                        source.url,
                        source.headers,
                        destination,
                        size=source.file_size,
                        md5=source.content_md5,
                        policy=DownloadPolicy(
                            attempts=self.settings.external_download_attempts,
                            workers=self.settings.external_download_workers,
                            range_bytes=self.settings.external_download_range_bytes,
                            deadline_seconds=self.settings.external_download_deadline_seconds,
                        ),
                        progress=report_progress,
                    )

            def download():
                if not self.settings.runtime_resource_limits_enabled:
                    return transfer()
                from .runtime_resources import slot
                from .ooosplat_experiment import queue_directory

                with self.session_factory() as session:
                    admitted = session.get(Job, internal_job_id).created_at.timestamp()
                with slot(self.settings.data_root / "runtime-resources", "download",
                          self.settings.runtime_download_slots, job_id=internal_job_id,
                          priority_ns=int(admitted * 1e9),
                          database=queue_directory(self.settings).parent / "queue.db",
                          checkpoint=checkpoint):
                    return transfer()

            # Do not bypass the platform's current job authorization with a
            # cached copy from a different job.
            if isinstance(request.input, ExternalTicketInput) or not self.settings.source_reuse_enabled:
                return download()
            from .source_reuse import SourceReuse, identity

            def reuse_event():
                with self.session_factory() as session:
                    job = session.get(Job, internal_job_id)
                    append_event(session, job, stage=job.stage, progress=job.progress,
                                 message="Reusing local source file after size and MD5 verification; SHA-256 recorded",
                                 kind="log")
                    session.commit()

            # Same platform dataset only. Recheck the exact bytes against the
            # NEW descriptor, even when old temporary URL credentials are gone.
            with self.session_factory() as session:
                previous = list(session.scalars(
                    select(Job.id).join(ExternalJob, ExternalJob.internal_job_id == Job.id)
                    .where(ExternalJob.dataset_id == request.dataset_key,
                           Job.status == "completed", Job.id != internal_job_id)
                    .order_by(Job.completed_at.desc()).limit(4)
                ))
            filename = "input.zip" if request.source_format == "image_zip" else "input.mp4"
            cache = SourceReuse(self.settings.data_root / "runtime-source-index",
                                self.settings.jobs_dir)
            from .ooosplat_experiment import queue_directory
            return cache.get_or_download(
                identity(request), destination, download,
                candidates=[self.settings.jobs_dir / item / "source" / filename for item in previous],
                checkpoint=checkpoint,
                on_hit=reuse_event,
                timing_database=queue_directory(self.settings).parent / "queue.db",
                job_id=internal_job_id,
            )
        except ExternalProtocolError:
            destination.unlink(missing_ok=True)
            raise
        except SourceTicketError as exc:
            destination.unlink(missing_ok=True)
            raise ExternalProtocolError(str(exc), exc.code) from None
        except (OSError, httpx.HTTPError, SourceDownloadError) as exc:
            destination.unlink(missing_ok=True)
            raise ExternalProtocolError(
                str(exc)
                if isinstance(exc, SourceDownloadError)
                else f"source file download failed: {type(exc).__name__}",
                "INPUT_DOWNLOAD_FAILED",
            ) from exc

    def download_video(self, internal_job_id: str, destination: Path) -> ExternalJobRequest:
        # Retain the existing video helper for legacy callers and queued jobs.
        request = self._download_request(internal_job_id)
        if request.source_format != "video_mp4":
            raise ExternalProtocolError("source is not a video", "INVALID_INPUT")
        self._download_file(internal_job_id, request, destination)
        try:
            probe_video(destination, self.settings.ffprobe_bin)
        except ValueError as exc:
            destination.unlink(missing_ok=True)
            raise ExternalProtocolError(str(exc), "INPUT_VIDEO_INVALID") from exc
        self.set_status(internal_job_id, "processing")
        return request

    def download_source(self, internal_job_id: str, source_dir: Path) -> Path:
        """Return the same file/directory input used by the existing local worker."""
        request = self._download_request(internal_job_id)
        if request.source_format == "video_mp4":
            destination = source_dir / "input.mp4"
            self.download_video(internal_job_id, destination)
            return destination
        archive = source_dir / "input.zip"
        destination = source_dir / "input.images"
        digest = self._download_file(internal_job_id, request, archive)
        try:
            metadata = extract_image_archive(
                archive,
                destination,
                self.settings.max_upload_bytes,
                min_photos=MIN_NEW_RECONSTRUCTION_PHOTOS if request.recapture is None else 2,
            )
        except TooFewPhotosError as exc:
            archive.unlink(missing_ok=True)
            code = "INPUT_TOO_FEW_PHOTOS" if request.recapture is None else "INPUT_ARCHIVE_INVALID"
            raise ExternalProtocolError(str(exc), code) from exc
        except (
            ValueError,
            OSError,
            zipfile.BadZipFile,
            NotImplementedError,
            RuntimeError,
            Image.DecompressionBombError,
        ) as exc:
            archive.unlink(missing_ok=True)
            raise ExternalProtocolError(
                f"source image archive is invalid: {exc}", "INPUT_ARCHIVE_INVALID"
            ) from exc
        with self.session_factory() as session:
            job = session.get(Job, internal_job_id)
            if job is None or job.upload is None:
                raise ExternalProtocolError("upload metadata is missing", "INVALID_INPUT")
            upload = job.upload
            upload.content_type = IMAGE_DATASET_TYPE
            upload.received_bytes = request.input.files[0].file_size
            upload.actual_sha256 = digest
            upload.probe_json = json.dumps(metadata, ensure_ascii=False, sort_keys=True)
            upload.completed_at = utcnow()
            session.commit()
        self.set_status(internal_job_id, "processing")
        return destination

    def _send_callback(self, request: ExternalJobRequest, body: dict[str, Any]) -> None:
        last_error: Exception | None = None
        for attempt in range(self.settings.external_callback_attempts):
            try:
                with httpx.Client(timeout=self.timeout, follow_redirects=False,
                                  trust_env=request.result_transport == "http") as client:
                    response = client.request(
                        request.callback.method,
                        request.callback.url,
                        headers=request.callback.headers,
                        json=body,
                    )
                    response.raise_for_status()
                    return
            except (httpx.HTTPError, OSError) as exc:
                last_error = exc
                if attempt + 1 < self.settings.external_callback_attempts:
                    time.sleep(min(30.0, 2.0**attempt))
        raise ExternalCallbackDeliveryError(
            f"platform callback failed: {type(last_error).__name__}", "OUTPUT_UPLOAD_FAILED"
        )

    def _publication_request(
        self,
        internal_job_id: str,
        label: str,
        send: Callable[[httpx.Client], httpx.Response],
    ) -> httpx.Response:
        """Retry a fixed declaration/identical PUT, rebuilding its body each time."""
        attempts = self.settings.external_upload_attempts
        timeout = httpx.Timeout(self.settings.external_upload_timeout_seconds, connect=30)
        problem = "unknown transport error"
        for attempt in range(attempts):
            with self.session_factory() as session:
                job = session.get(Job, internal_job_id)
                if job is None or job.cancel_requested or job.status == "cancelled":
                    from .pipeline import JobCancelled

                    raise JobCancelled("job cancelled during publication")
            try:
                with httpx.Client(
                    timeout=timeout, follow_redirects=False, trust_env=False
                ) as client:
                    response = send(client)
                if 200 <= response.status_code < 300:
                    return response
                problem = f"HTTP {response.status_code}"
                if response.status_code not in {408, 425, 429, 500, 502, 503, 504}:
                    raise ExternalProtocolError(
                        f"{label} failed: {problem}", "OUTPUT_UPLOAD_FAILED",
                        http_status=response.status_code,
                    )
            except (httpx.TransportError, OSError) as exc:
                problem = type(exc).__name__
            if attempt + 1 < attempts:
                message = f"{label} retry {attempt + 1}/{attempts}: {problem} (local model retained)"
                LOG.warning("%s", message)
                with self.session_factory() as session:
                    job = session.get(Job, internal_job_id)
                    if job is not None:
                        append_event(
                            session,
                            job,
                            stage=job.stage,
                            progress=job.progress,
                            message=message,
                            kind="log",
                            level="warning",
                        )
                        session.commit()
                time.sleep(min(30, 2**attempt))
        raise ExternalProtocolError(
            f"{label} failed after {attempts} attempts: {problem}", "OUTPUT_UPLOAD_FAILED"
        )

    def publish(
        self,
        internal_job_id: str,
        files: dict[str, Path],
        *,
        started_at: datetime | None,
        summary_path: Path,
    ) -> None:
        request = self.request_for_job(internal_job_id)
        if request is None:
            raise ExternalProtocolError("external job state is missing")
        descriptors: list[dict[str, Any]] = []
        metadata: dict[str, dict[str, Any]] = {}
        for role, (relative_path, content_type) in OUTPUT_SPECS.items():
            path = files[role]
            if not path.is_file():
                raise ExternalProtocolError(
                    f"required output is missing: {relative_path}", "RECONSTRUCTION_FAILED"
                )
            item = {
                "role": role,
                "relative_path": relative_path,
                "content_type": content_type,
                "file_size": path.stat().st_size,
                "content_md5": _md5_file(path),
                "required": True,
            }
            descriptors.append(item)
            metadata[role] = {**item, "path": path}

        # Non-secret, durable manifest: a failed publication can be retried
        # without downloading inputs, launching COLMAP, or touching a GPU.
        write_manifest(
            self.settings.jobs_dir / internal_job_id,
            internal_job_id,
            request.job_id,
            request.dataset_key,
            metadata,
            summary_path,
        )

        if request.result_transport == "rocketmq":
            callback_outputs = self._upload_mq_outputs(
                internal_job_id, request, descriptors, metadata,
            )
        else:
            callback_outputs = self._upload_legacy_outputs(
                internal_job_id, request, descriptors, metadata,
            )

        summary = load_summary(summary_path) or {}
        duration = max(
            0.0,
            (datetime.now(timezone.utc) - _utc(started_at or utcnow())).total_seconds(),
        )
        metrics = {
            "algorithm_version": summary.get("algorithm") or ALGORITHM_VERSION,
            "sog_version": "1",
            "duration_sec": round(duration, 3),
            "input_frame_count": _extract_number(
                summary,
                ("input_frame_count", "input_images", "registered_images", "num_images"),
            ),
            "gaussian_count": _extract_number(
                summary, ("gaussian_count", "gaussians", "num_gaussians", "splats")
            ),
            "coordinate_system": "right_handed_y_up",
        }
        if summary.get("algorithm"):
            result = reconstruction_result(summary)
            metrics.update(result.model_dump(exclude_none=True, exclude={"elapsed_seconds"}))
            metrics["metrics_schema_version"] = 2
            if result.input_images is not None:
                metrics["input_frame_count"] = result.input_images
            if result.gaussians is not None:
                metrics["gaussian_count"] = result.gaussians
        # Do not relabel wall-clock duration_sec or summary.elapsed_seconds as
        # processing time. The same interval-union ledger powers the local App.
        # This is a measured snapshot at callback creation; the final callback
        # network acknowledgement is necessarily outside that snapshot.
        with self.session_factory() as session:
            job = session.get(Job, internal_job_id)
            if job is not None:
                timings = {}
                timing_events = list(session.scalars(select(JobEvent).where(
                    JobEvent.job_id == job.id, JobEvent.kind.in_(["stage", "timing"]),
                ).order_by(JobEvent.created_at, JobEvent.sequence)))
                for variant in ("stage4", "stage6", "stage5", "ooosplat-full"):
                    timings.update(
                        read_job_timings(
                            self.settings.data_root / variant / "queue.db",
                            [job],
                            events_by_job={job.id: timing_events},
                        )
                    )
                timing = timings.get(internal_job_id)
                if timing is not None:
                    metrics["timing"] = timing.model_dump()
                    if timing.processing_seconds is not None:
                        metrics["processing_seconds"] = timing.processing_seconds
        callback_body = {
            "job_id": request.job_id,
            "dataset_id": request.dataset_id,
            "status": "success",
            "external_job_id": internal_job_id,
            "outputs": callback_outputs,
            "metrics": metrics,
            "message": "ok",
        }
        with self.session_factory() as session:
            external = session.scalar(
                select(ExternalJob).where(ExternalJob.internal_job_id == internal_job_id)
            )
            if external is not None:
                external.output_json = json.dumps(callback_body, ensure_ascii=False, sort_keys=True)
                external.status = "uploaded"
                session.commit()
        self._send_callback(request, callback_body)
        with self.session_factory() as session:
            external = session.scalar(
                select(ExternalJob).where(ExternalJob.internal_job_id == internal_job_id)
            )
            if external is not None:
                external.status = "completed"
                external.callback_status = "success"
                external.request_json = None
                session.commit()

    def _upload_mq_outputs(self, internal_job_id, request, descriptors, metadata):
        """Renew short-lived tickets and resume at the first unconfirmed PUT."""
        md = hashlib.sha256(json.dumps(descriptors, sort_keys=True).encode()).hexdigest()
        receipt_path = self.settings.jobs_dir / internal_job_id / "mq-output-receipts.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if receipt["job_id"] != request.job_id or receipt["manifest_sha256"] != md:
                raise ExternalProtocolError("Output manifest changed", "OUTPUT_UPLOAD_FAILED")
        else:
            receipt = {"job_id": request.job_id, "manifest_sha256": md, "outputs": {}}
        completed = receipt["outputs"]

        def invalid():
            return ExternalProtocolError("Invalid MQ upload ticket declaration", "OUTPUT_UPLOAD_FAILED")

        for _ in range(3):
            if set(completed) == set(OUTPUT_SPECS):
                return [completed[role] for role in OUTPUT_SPECS]
            response = self._publication_request(
                internal_job_id, "upload URL endpoint", lambda client: client.request(
                    request.upload.method, request.upload.url, headers=request.upload.headers,
                    json={"job_id": request.job_id, "outputs": descriptors},
                ),
            )
            plan = _response_json(response, "upload URL endpoint")
            if (plan.get("accepted", True) is not True or plan.get("job_id", request.job_id) != request.job_id
                    or not isinstance(plan.get("files"), list)):
                raise invalid()
            try:
                expiry = datetime.fromisoformat(plan["expires_at"].replace("Z", "+00:00"))
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                raise invalid() from error
            tickets = {}
            for ticket in plan["files"]:
                if not isinstance(ticket, dict):
                    raise invalid()
                role, key = ticket.get("role"), ticket.get("object_key")
                if (role not in OUTPUT_SPECS or role in tickets or ticket.get("method") != "PUT"
                        or not isinstance(key, str) or not key or ":" in key or "?" in key
                        or len(key) > 512 or any(p in ("", ".", "..") for p in key.split("/"))):
                    raise invalid()
                relative_path, content_type = OUTPUT_SPECS[role]
                if (ticket.get("relative_path", relative_path) != relative_path
                        or ticket.get("content_type", content_type) != content_type
                        or ticket.get("required", True) is not True
                        or (role in completed and key != completed[role]["object_key"])):
                    raise invalid()
                _validate_url(self.settings, str(ticket.get("url", "")), f"{role}.url")
                signed = urlparse(ticket["url"])
                if (signed.username is not None or signed.password is not None or signed.fragment
                        or (signed.scheme != "https" and signed.hostname != "127.0.0.1")):
                    raise invalid()
                tickets[role] = ticket
            if set(tickets) != set(OUTPUT_SPECS):
                raise invalid()
            for role in OUTPUT_SPECS:
                if role in completed:
                    continue
                if _utc(expiry) <= datetime.now(timezone.utc):
                    break
                ticket, info = tickets[role], metadata[role]
                headers = httpx.Headers(ticket.get("headers", {}))
                headers.setdefault("Content-Length", str(info["file_size"]))
                try:
                    self._publication_request(
                        internal_job_id, f"upload {role}", lambda client: client.put(
                            ticket["url"], headers=headers, content=_file_stream(info["path"]),
                        ),
                    )
                except ExternalProtocolError as error:
                    if error.http_status not in {401, 403, 410}:
                        raise
                    break
                completed[role] = {
                    "role": role, "relative_path": info["relative_path"],
                    "object_key": ticket["object_key"], "file_size": info["file_size"],
                    "content_md5": info["content_md5"],
                }
                write_json(receipt_path, receipt)
        if set(completed) == set(OUTPUT_SPECS):
            return [completed[role] for role in OUTPUT_SPECS]
        raise ExternalProtocolError("MQ upload tickets expired repeatedly", "OUTPUT_UPLOAD_FAILED")

    def _upload_legacy_outputs(self, internal_job_id, request, descriptors, metadata):
        try:
            response = self._publication_request(
                internal_job_id,
                "upload URL endpoint",
                lambda client: client.request(
                    request.upload.method,
                    request.upload.url,
                    headers=request.upload.headers,
                    json={"job_id": request.job_id, "outputs": descriptors},
                ),
            )
            upload_plan = _response_json(response, "upload URL endpoint")
        except (httpx.HTTPError, OSError) as exc:
            raise ExternalProtocolError(
                f"could not request output upload URLs: {type(exc).__name__}",
                "OUTPUT_UPLOAD_FAILED",
            ) from exc
        if not upload_plan.get("accepted") or upload_plan.get("job_id") != request.job_id:
            raise ExternalProtocolError(
                "platform rejected the output declaration", "OUTPUT_UPLOAD_FAILED"
            )
        expires_at = upload_plan.get("expires_at")
        if expires_at:
            try:
                parsed_expiry = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ExternalProtocolError(
                    "upload plan contains an invalid expires_at", "OUTPUT_UPLOAD_FAILED"
                ) from exc
            if _utc(parsed_expiry) <= datetime.now(timezone.utc):
                raise ExternalProtocolError(
                    "output upload URLs have expired", "OUTPUT_UPLOAD_FAILED"
                )

        returned: dict[str, dict[str, Any]] = {}
        for item in upload_plan.get("files", []):
            if not isinstance(item, dict):
                continue
            canonical = OUTPUT_ROLE_ALIASES.get(str(item.get("role")), str(item.get("role")))
            if canonical in OUTPUT_SPECS:
                returned[canonical] = item
        if set(returned) != set(OUTPUT_SPECS):
            missing = sorted(set(OUTPUT_SPECS) - set(returned))
            raise ExternalProtocolError(
                f"upload plan is missing required roles: {', '.join(missing)}",
                "OUTPUT_UPLOAD_FAILED",
            )

        callback_outputs: list[dict[str, Any]] = []
        for canonical, item in returned.items():
            expected_path, expected_type = OUTPUT_SPECS[canonical]
            info = metadata[canonical]
            if (
                item.get("relative_path") != expected_path
                or str(item.get("method", "")).upper() != "PUT"
                or item.get("content_type") != expected_type
                or not item.get("required")
            ):
                raise ExternalProtocolError(
                    f"upload descriptor for {canonical} violates the protocol",
                    "OUTPUT_UPLOAD_FAILED",
                )
            _validate_url(self.settings, str(item.get("url", "")), f"{canonical}.url")
            try:
                upload_headers = dict(item.get("headers", {}))
                upload_headers.setdefault("Content-Length", str(info["file_size"]))
                self._publication_request(
                    internal_job_id,
                    f"upload {canonical}",
                    lambda client, item=item, upload_headers=upload_headers, info=info: (
                        client.request(
                            item["method"],
                            item["url"],
                            headers=upload_headers,
                            content=_file_stream(info["path"]),
                        )
                    ),
                )
            except (httpx.HTTPError, OSError) as exc:
                raise ExternalProtocolError(
                    f"upload failed for {canonical}: {type(exc).__name__}", "OUTPUT_UPLOAD_FAILED"
                ) from exc
            callback_outputs.append(
                {
                    "role": item["role"],
                    "relative_path": expected_path,
                    "object_key": item["object_key"],
                    "file_size": info["file_size"],
                    "content_md5": info["content_md5"],
                }
            )
        return callback_outputs

    def callback_failure(
        self,
        internal_job_id: str,
        error: Exception,
        *,
        preserve_request: bool = False,
        stage: str | None = None,
    ) -> None:
        request = self.request_for_job(internal_job_id)
        if request is None:
            return
        code = error.code if isinstance(error, ExternalProtocolError) else None
        body = {
            "job_id": request.job_id,
            "dataset_id": request.dataset_id,
            "status": "failed",
            "external_job_id": internal_job_id,
            "error": reconstruction_error(code, error, stage),
            "metrics": {"duration_sec": 0},
        }
        self._send_callback(request, body)
        with self.session_factory() as session:
            external = session.scalar(
                select(ExternalJob).where(ExternalJob.internal_job_id == internal_job_id)
            )
            if external is not None:
                external.status = "failed"
                external.callback_status = "failed"
                external.output_json = json.dumps(body, ensure_ascii=False, sort_keys=True)
                if not preserve_request:
                    external.request_json = None
                session.commit()

    @staticmethod
    def purge_workspace(job_dir: Path, *, preserve_failure_logs: bool = False) -> None:
        if job_dir.is_dir():
            if not preserve_failure_logs:
                shutil.rmtree(job_dir)
                return
            for child in job_dir.iterdir():
                if (
                    child.name == "failure-diagnostics"
                    and child.is_dir()
                    and not child.is_symlink()
                ):
                    continue
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
