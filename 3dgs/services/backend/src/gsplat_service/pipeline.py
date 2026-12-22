from __future__ import annotations

import codecs
import json
import math
import mimetypes
import os
import re
import selectors
import signal
import subprocess
import time
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .external_protocol import (
    ExternalCallbackDeliveryError,
    ExternalJobIO,
    ExternalProtocolError,
)
from .image_datasets import IMAGE_DATASET_TYPE, prepare_job_source
from .failure_diagnostics import log_tail
from .failure_diagnostics import preserve as preserve_failure_diagnostics
from .media import sha256_file
from .models import Job, Upload, utcnow
from .presets import PipelinePreset, resolve_preset
from .processing_phases import PHASES as TIMING_PHASES
from .public_errors import reconstruction_error
from .repository import add_artifact, append_event

ANSI_ESCAPE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
TQDM_PROGRESS = re.compile(r"(?P<current>\d{1,9})/(?P<total>\d{1,9})")
STEP_PROGRESS = re.compile(r"\bStep:?\s+(?P<step>\d{1,9})\b", re.IGNORECASE)
COLMAP_REGISTERED = re.compile(
    r"Registering image #\d+\s+\((?:num_reg_frames\s*=\s*)?(?P<count>\d+)\)"
)
SENTINEL = re.compile(
    r"^@@GSPLAT_EVENT\t(?P<stage>[a-z_]+)\t(?P<progress>\d+(?:\.\d+)?)\t(?P<message>.*)$"
)
SFM_PHASE_PREFIX = "@@GSPLAT_SFM_PHASE\t"
SFM_COUNTER = re.compile(
    r"(?P<action>Processed file|Indexing image|Processing image pair|Processing image|"
    r"Verifying image pair|Processing batch|Processing block|Undistorting image)"
    r"\s*\[(?P<current>\d+)/(?P<total>\d+)\]"
)

STAGE_RANGES: dict[str, tuple[float, float]] = {
    "queued": (0.0, 0.0),
    "probing_video": (0.0, 2.0),
    "extracting_frames": (2.0, 12.0),
    "reconstructing": (12.0, 32.0),
    "worldmirror": (12.0, 32.0),
    "colmap": (32.0, 56.0),
    "validating": (56.0, 60.0),
    "aligning": (56.0, 62.0),
    "training": (62.0, 92.0),
    "exporting": (92.0, 99.0),
    "completed": (100.0, 100.0),
}


class PipelineError(RuntimeError):
    pass


class JobCancelled(PipelineError):
    pass


def clean_output(value: str) -> str:
    return ANSI_ESCAPE.sub("", value).strip()


def global_progress(stage: str, stage_progress: float) -> float:
    start, end = STAGE_RANGES.get(stage, (0.0, 99.0))
    bounded = max(0.0, min(100.0, stage_progress)) / 100.0
    return start + (end - start) * bounded


class PipelineRunner:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        *,
        preset_override: PipelinePreset | None = None,
    ):
        self.settings = settings
        self.session_factory = session_factory
        # Isolated experiment workers can use a different real trainer/export
        # contract. Production callers retain the unchanged default preset.
        self.preset_override = preset_override
        self._last_stage = "queued"
        self._last_progress = -1.0
        self._last_stage_progress = 0.0
        self._last_update = 0.0
        self._colmap_image_total: int | None = None
        self._sfm_context: dict | None = None
        self._last_timing_phase: str | None = None

    def _timing_phase(self, job_id: str, phase: str) -> None:
        if phase not in TIMING_PHASES or phase == self._last_timing_phase:
            return
        session, job = self._with_job(job_id)
        try:
            # Timing is an additive event, never a new job stage/progress.
            append_event(session, job, stage=job.stage, progress=job.progress,
                         stage_progress=job.stage_progress, message=phase, kind="timing")
            session.commit()
            self._last_timing_phase = phase
        finally:
            session.close()

    def _with_job(self, job_id: str) -> tuple[Session, Job]:
        session = self.session_factory()
        job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if job is None:
            session.close()
            raise PipelineError("job not found")
        return session, job

    def _event(
        self,
        job_id: str,
        stage: str,
        stage_progress: float,
        message: str,
        *,
        kind: str = "progress",
        level: str = "info",
        force: bool = False,
    ) -> None:
        overall = global_progress(stage, stage_progress)
        now = time.monotonic()
        if (
            not force
            and stage == self._last_stage
            and overall - self._last_progress < 0.5
            and now - self._last_update < 3.0
        ):
            return
        session, job = self._with_job(job_id)
        try:
            # Merge, evaluation and preview messages can follow a training bar
            # that already reached 100%.  Never make App progress move backward.
            overall = max(overall, job.progress or 0.0)
            if job.stage == stage:
                stage_progress = max(stage_progress, job.stage_progress or 0.0)
            append_event(
                session,
                job,
                stage=stage,
                progress=overall,
                stage_progress=stage_progress,
                message=clean_output(message)[:4000] or stage,
                kind=kind,
                level=level,
            )
            session.commit()
        finally:
            session.close()
        self._last_stage = stage
        self._last_progress = overall
        self._last_stage_progress = stage_progress
        self._last_update = now

    def _is_cancelled(self, job_id: str) -> bool:
        with self.session_factory() as session:
            job = session.get(Job, job_id)
            return job is None or job.cancel_requested or job.status == "cancelled"

    def _colmap_total_images(self, job_id: str) -> int:
        if self._colmap_image_total:
            return self._colmap_image_total
        with self.session_factory() as session:
            job = session.get(Job, job_id)
            project = Path(job.project_path) if job and job.project_path else None
        if project is None:
            return 0
        # Prepared video frames and image datasets share this authoritative
        # inventory. Do not use the sparse model's registered subset as total.
        try:
            manifest = json.loads((project / "frames/manifest.json").read_text())
            names = manifest.get("database_image_order") if isinstance(manifest, dict) else None
            if isinstance(names, list) and names and all(isinstance(n, str) for n in names):
                self._colmap_image_total = len(set(names))
                return self._colmap_image_total
        except (OSError, ValueError):
            pass
        # Compatibility with older jobs, and partially prepared inventories.
        for relative in ("frames/dense", "colmap/input", "dataset/input"):
            directory = project / relative
            if directory.is_dir():
                total = sum(
                    1
                    for item in directory.iterdir()
                    if item.is_file() and item.suffix.lower() in {".png", ".jpg", ".jpeg"}
                )
                if total:
                    self._colmap_image_total = total
                    return total
        # Retry on a later record if the directory has not been populated yet.
        return 0

    @staticmethod
    def _stop_process(process: subprocess.Popen[bytes], grace_seconds: int = 10) -> None:
        if process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=grace_seconds)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)

    def _handle_record(self, job_id: str, record: str, iterations: int) -> None:
        line = clean_output(record)
        if not line:
            return
        if line.startswith("@@GSPLAT_TIMING\t"):
            self._timing_phase(job_id, line.split("\t", 1)[1])
            return
        if line.startswith(SFM_PHASE_PREFIX):
            try:
                context = json.loads(line[len(SFM_PHASE_PREFIX) :])
                start, end = float(context["start"]), float(context["end"])
                total, base = context["total"], context["registered_base"]
                if (
                    context["phase"]
                    not in {
                        "features",
                        "matching",
                        "verification",
                        "pair_matching",
                        "seed_triangulation",
                        "main_map",
                        "registration",
                        "triangulation",
                        "bundle_adjustment",
                        "undistortion",
                    }
                    or not isinstance(context["label"], str)
                    or not context["label"]
                    or not math.isfinite(start)
                    or not math.isfinite(end)
                    or not 0 <= start <= end <= 100
                    or type(total) is not int
                    or type(base) is not int
                    or not 0 <= base <= total
                ):
                    return
            except (ValueError, TypeError, KeyError):
                return
            context.update(start=start, end=end)
            self._sfm_context = context
            self._event(job_id, "colmap", start, context["label"], kind="stage", force=True)
            self._timing_phase(job_id, {
                "features": "feature_extraction", "matching": "feature_matching",
                "pair_matching": "feature_matching", "verification": "geometry_verification",
                "undistortion": "undistortion",
            }.get(context["phase"], "mapping_ba"))
            return
        sentinel = SENTINEL.match(line)
        if sentinel:
            self._event(
                job_id,
                sentinel.group("stage"),
                float(sentinel.group("progress")),
                sentinel.group("message"),
                kind="stage",
                force=True,
            )
            return
        if "Running trajectory rendering" in line:
            # Upstream gsplat renders a trajectory at intermediate evaluation
            # steps (7k by default) and then resumes optimization.  Keep this
            # inside the training stage; the shell pipeline emits an explicit
            # exporting sentinel only after the trainer has actually exited.
            if self._last_stage == "training":
                self._event(
                    job_id,
                    "training",
                    self._last_stage_progress,
                    "Running evaluation and rendering the camera trajectory",
                    kind="stage",
                    force=True,
                )
            return
        if self._last_stage == "colmap":
            if self._sfm_context is not None:
                self._handle_sfm_record(job_id, line)
                return
            registered = COLMAP_REGISTERED.search(line)
            if registered:
                total = self._colmap_total_images(job_id)
                if total:
                    count = min(int(registered.group("count")), total)
                    self._event(
                        job_id,
                        "colmap",
                        min(95.0, count * 95.0 / total),
                        f"COLMAP registered {count}/{total} frames",
                    )
                return
            activity = None
            if "Global bundle adjustment" in line:
                activity = "COLMAP is running global bundle adjustment to optimize cameras and 3D points"
            elif "Extracting colors" in line:
                activity = "COLMAP is extracting 3D point colors"
            if activity:
                # BA has no known total iteration count: report real activity,
                # never invent an increasing percent based on elapsed time.
                self._event(
                    job_id, "colmap", self._last_stage_progress, activity, kind="stage", force=True
                )
                return

        if self._last_stage == "training":
            matches = list(TQDM_PROGRESS.finditer(line))
            training_matches = [
                match for match in matches if int(match.group("total")) == iterations
            ]
            if training_matches:
                match = training_matches[-1]
                current = int(match.group("current"))
                self._event(
                    job_id,
                    "training",
                    current * 100.0 / iterations,
                    f"Training iteration {current}/{iterations}",
                )
                return
            step = STEP_PROGRESS.search(line)
            if step:
                current = min(int(step.group("step")) + 1, iterations)
                self._event(
                    job_id,
                    "training",
                    current * 100.0 / iterations,
                    f"Training iteration {current}/{iterations}",
                )

    def _handle_sfm_record(self, job_id: str, line: str) -> None:
        context = self._sfm_context
        assert context is not None
        phase, label = context["phase"], context["label"]
        fraction = None
        message = None
        registered = COLMAP_REGISTERED.search(line)
        if registered and phase in {"main_map", "registration"} and context["total"]:
            total = context["total"]
            count = min(int(registered.group("count")), total)
            base = context["registered_base"]
            fraction = max(0, count - base) / max(1, total - base)
            message = f"{label}: current model registered {count}/{total} frames"
        counter = SFM_COUNTER.search(line)
        if counter:
            current, total = int(counter["current"]), int(counter["total"])
            if total > 0 and 0 <= current <= total:
                action = counter["action"]
                if phase == "features" and action == "Processed file":
                    fraction = current / total
                elif phase == "matching":
                    # These are substage work weights, not predicted seconds.
                    if action == "Indexing image":
                        fraction = 0.15 * current / total
                    elif action == "Processing image":
                        fraction = (
                            (0.15 + 0.65 * current / total)
                            if total == context["total"]
                            else (0.8 + 0.2 * current / total)
                        )
                elif phase in {"verification", "pair_matching"} and action in {
                    "Processing image pair",
                    "Verifying image pair",
                    "Processing batch",
                    "Processing block",
                }:
                    fraction = current / total
                elif phase == "undistortion" and action == "Undistorting image":
                    fraction = current / total
                if fraction is not None:
                    detail = {
                        "Processed file": "Feature extraction",
                        "Indexing image": "Indexing images for retrieval",
                        "Processing image": (
                            "Sequential matching" if total == context["total"] else "Loop retrieval"
                        ),
                        "Processing image pair": "Processing image pairs",
                        "Verifying image pair": "Geometric verification",
                        "Processing batch": "Geometric verification batch",
                        "Processing block": "Matching batch",
                        "Undistorting image": "Undistortion",
                    }[action]
                    message = f"{label}: {detail} {current}/{total}"
        if fraction is not None:
            # Several official counters are printed before their work finishes.
            # The next phase marker, not a final counter, confirms completion.
            progress = context["start"] + (context["end"] - context["start"]) * min(0.99, fraction)
            self._event(job_id, "colmap", progress, message)
        elif "Global bundle adjustment" in line or "Extracting colors" in line:
            activity = (
                "Global bundle adjustment" if "Global bundle adjustment" in line else "Extracting 3D point colors"
            )
            self._event(
                job_id,
                "colmap",
                self._last_stage_progress,
                f"{label}: {activity}",
                kind="stage",
                force=True,
            )

    def _run_pipeline_process(
        self,
        job_id: str,
        command: list[str],
        environment: dict[str, str],
        log_path: Path,
        iterations: int,
    ) -> None:
        process = subprocess.Popen(
            command,
            cwd=str(Path(command[1]).resolve().parent.parent),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            bufsize=0,
        )
        session, job = self._with_job(job_id)
        try:
            job.process_pid = process.pid
            session.commit()
        finally:
            session.close()

        assert process.stdout is not None
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        last_cancel_check = 0.0
        with log_path.open("a", encoding="utf-8") as log:
            while True:
                events = selector.select(timeout=0.5)
                if events:
                    chunk = os.read(process.stdout.fileno(), 64 * 1024)
                    if chunk:
                        text_chunk = decoder.decode(chunk)
                        log.write(text_chunk)
                        log.flush()
                        pending += text_chunk
                        records = re.split(r"[\r\n]", pending)
                        pending = records.pop()
                        for record in records:
                            self._handle_record(job_id, record, iterations)
                    elif process.poll() is not None:
                        break
                elif process.poll() is not None:
                    break

                now = time.monotonic()
                if now - last_cancel_check >= 1.0:
                    last_cancel_check = now
                    if self._is_cancelled(job_id):
                        self._stop_process(process, 45 if "SPLAT_RECAPTURE_REQUEST" in environment else 10)
                        raise JobCancelled("job cancelled by user")

            pending += decoder.decode(b"", final=True)
            if pending:
                self._handle_record(job_id, pending, iterations)
        selector.close()
        return_code = process.wait()
        if return_code != 0:
            detail = log_tail(log_path, limit=16 * 1024)[-3000:]
            suffix = f"\n{detail}" if detail else ""
            raise PipelineError(f"pipeline exited with status {return_code}{suffix}")

    def _run_sog_conversion(self, job_id: str, ply_path: Path, sog_path: Path) -> None:
        self._timing_phase(job_id, "sog_conversion")
        self._event(job_id, "exporting", 35.0, "Compressing the mobile SOG model", force=True)
        transform_command = [self.settings.splat_transform_bin]
        if self.settings.splat_transform_node_bin is not None:
            transform_command = [
                str(self.settings.splat_transform_node_bin),
                str(Path(self.settings.splat_transform_bin).resolve()),
            ]
        command = transform_command + [
            "--no-tty",
            "--overwrite",
            "--gpu",
            self.settings.splat_transform_gpu,
            str(ply_path),
            str(sog_path),
        ]
        log_path = sog_path.parent.parent / "logs" / "sog-transform.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        environment = os.environ.copy()
        if self.settings.splat_transform_dri_prime:
            environment["DRI_PRIME"] = self.settings.splat_transform_dri_prime
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                command,
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            session, job = self._with_job(job_id)
            try:
                job.process_pid = process.pid
                session.commit()
            finally:
                session.close()

            while process.poll() is None:
                if self._is_cancelled(job_id):
                    self._stop_process(process)
                    raise JobCancelled("job cancelled by user")
                if time.monotonic() - started > 3600:
                    self._stop_process(process)
                    raise PipelineError("SOG conversion timed out after 3600 seconds")
                time.sleep(0.5)

        if process.returncode != 0 or not sog_path.is_file():
            detail = clean_output(log_path.read_text(encoding="utf-8", errors="replace"))[-2000:]
            raise PipelineError(f"SOG conversion failed: {detail or process.returncode}")

    def _register_file(
        self,
        session: Session,
        job: Job,
        job_dir: Path,
        kind: str,
        path: Path,
        content_type: str | None = None,
    ) -> dict:
        resolved = path.resolve()
        if not resolved.is_relative_to(job_dir.resolve()) or not resolved.is_file():
            raise PipelineError(f"invalid artifact path for {kind}")
        digest = sha256_file(resolved)
        size = resolved.stat().st_size
        add_artifact(
            session,
            job,
            kind=kind,
            filename=path.name,
            path=str(resolved),
            content_type=content_type
            or mimetypes.guess_type(path.name)[0]
            or "application/octet-stream",
            size_bytes=size,
            sha256=digest,
        )
        return {"kind": kind, "filename": path.name, "size_bytes": size, "sha256": digest}

    def _publish_artifacts(
        self,
        job_id: str,
        job_dir: Path,
        preset_name: str,
        preset: PipelinePreset,
        *,
        prepared_sog: bool = False,
    ) -> None:
        result_dir = job_dir / "results"
        model = result_dir / "model.ply"
        checkpoint = result_dir / "checkpoint.pt"
        preview = result_dir / "trajectory_color.mp4"
        summary = job_dir / "summary.json"
        if not model.exists():
            raise PipelineError("pipeline did not publish model.ply")
        if preset.requires_checkpoint and not checkpoint.exists():
            raise PipelineError("training pipeline did not publish checkpoint.pt")

        output_dir = job_dir / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        sog = output_dir / "model.sog"
        try:
            if prepared_sog:
                if not sog.is_file() or sog.stat().st_size == 0:
                    raise PipelineError("prepared SOG artifact is missing")
            else:
                from .phase_scheduling.lease import slot
                with slot("sog_conversion"):
                    self._run_sog_conversion(job_id, model.resolve(), sog)
        except PipelineError as exc:
            if self.settings.require_sog:
                raise
            self._event(
                job_id,
                "exporting",
                50.0,
                str(exc),
                kind="log",
                level="warning",
                force=True,
            )

        external_io = ExternalJobIO(self.settings, self.session_factory)
        external_request = external_io.request_for_job(job_id)
        if external_request is not None:
            if not sog.is_file():
                raise PipelineError("pipeline did not publish model.sog")
            if not preview.is_file():
                raise PipelineError("pipeline did not publish model.mp4")
            self._event(
                job_id,
                "exporting",
                70.0,
                "Uploading PLY, SOG, and the preview video to platform storage",
                force=True,
            )
            with self.session_factory() as session:
                external_job = session.get(Job, job_id)
                started_at = external_job.started_at if external_job else None
            self._timing_phase(job_id, "artifact_upload")
            external_io.publish(
                job_id,
                {
                    "gaussian_ply": model,
                    "gaussian_sog": sog,
                    "preview_video": preview,
                },
                started_at=started_at,
                summary_path=summary,
            )
            self._event(
                job_id,
                "exporting",
                99.0,
                "Cloud upload and completion callback succeeded",
                force=True,
            )
            return

        self._event(job_id, "exporting", 70.0, "Validating and recording the reconstruction result", force=True)
        with self.session_factory() as session:
            job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
            if job is None:
                raise PipelineError("job disappeared while publishing artifacts")
            artifacts: list[dict] = []
            artifacts.append(
                self._register_file(
                    session, job, job_dir, "source_ply", model, "application/octet-stream"
                )
            )
            if checkpoint.is_file():
                artifacts.append(
                    self._register_file(
                        session,
                        job,
                        job_dir,
                        "checkpoint",
                        checkpoint,
                        "application/octet-stream",
                    )
                )
            if sog.is_file():
                artifacts.append(
                    self._register_file(session, job, job_dir, "mobile_sog", sog, "application/zip")
                )
            if preview.is_file():
                artifacts.append(
                    self._register_file(
                        session, job, job_dir, "preview_video", preview, "video/mp4"
                    )
                )
            if summary.is_file():
                artifacts.append(
                    self._register_file(
                        session, job, job_dir, "summary", summary, "application/json"
                    )
                )

            manifest_path = output_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "job_id": job.id,
                        "algorithm": preset.algorithm,
                        "preset": preset_name,
                        "pipeline": asdict(preset),
                        "gpu_index": job.gpu_index,
                        "compute_gpus": [
                            int(value) for value in self.settings.scene_gpus.split(",")
                        ],
                        "artifacts": artifacts,
                    },
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            self._register_file(
                session, job, job_dir, "manifest", manifest_path, "application/json"
            )
            session.commit()

    def run(self, job_id: str) -> dict:
        try:
            return self._run(job_id)
        except Exception as exc:
            # Failures can happen before the external process starts (for example,
            # a missing upload or bad deployment path). Persist those just like a
            # training failure so jobs never remain queued/running forever.
            notify_external = False
            with self.session_factory() as session:
                failed_job = session.get(Job, job_id)
                if failed_job is not None and failed_job.status not in {
                    "completed",
                    "failed",
                    "cancelled",
                }:
                    failed_job.status = "failed"
                    failed_job.stage = "failed"
                    failed_job.process_pid = None
                    failed_job.error_code = reconstruction_error(
                        getattr(exc, "code", None), exc, self._last_stage
                    )["code"]
                    failed_job.error_message = clean_output(str(exc))[-4000:]
                    failed_job.completed_at = utcnow()
                    append_event(
                        session,
                        failed_job,
                        stage="failed",
                        progress=failed_job.progress,
                        message=failed_job.error_message or "pipeline failed",
                        kind="stage",
                        level="error",
                    )
                    notify_external = failed_job.external_job is not None
                    session.commit()
            if notify_external:
                try:
                    ExternalJobIO(self.settings, self.session_factory).callback_failure(
                        job_id, exc, stage=self._last_stage,
                    )
                except Exception:
                    pass  # The original diagnosis is still stored locally.
            raise

    def _run(self, job_id: str) -> dict:
        external_io = ExternalJobIO(self.settings, self.session_factory)
        external_job = False
        job_dir: Path | None = None
        session, job = self._with_job(job_id)
        try:
            if job.status == "cancelled" or job.cancel_requested:
                return {"job_id": job_id, "status": "cancelled"}
            if job.status != "queued":
                return {"job_id": job_id, "status": job.status, "ignored": True}
            external_job = job.external_job is not None
            upload = session.get(Upload, job.upload_id)
            if upload is None:
                raise PipelineError("upload metadata is unavailable")
            preset = self.preset_override or resolve_preset(job.preset)
            if preset is None:
                raise PipelineError(f"unknown preset: {job.preset}")
            job_dir = (self.settings.jobs_dir / job.id).resolve()
            if not job_dir.is_relative_to(self.settings.jobs_dir.resolve()):
                raise PipelineError("invalid job directory")
            if job_dir.exists():
                raise PipelineError("job directory already exists; use retry to create a fresh job")
            (job_dir / "source").mkdir(parents=True)
            source = job_dir / "source" / "input.mp4"
            if not external_job:
                if upload.status != "ready" or not upload.storage_path:
                    raise PipelineError("validated upload is unavailable")
                source = prepare_job_source(
                    Path(upload.storage_path),
                    self.settings.upload_dir,
                    job_dir / "source",
                    image_dataset=upload.content_type == IMAGE_DATASET_TYPE,
                    extension=upload.extension,
                )
            job.status = "running"
            job.stage = "probing_video"
            job.progress = 0.0
            job.gpu_index = self.settings.worker_gpu_id
            job.project_path = str(job_dir)
            job.started_at = utcnow()
            session.commit()
        finally:
            session.close()

        try:
            self._event(
                job_id,
                "probing_video",
                0.0,
                "GPU worker claimed the job",
                kind="stage",
                force=True,
            )
            if external_job:
                self._event(
                    job_id,
                    "probing_video",
                    10.0,
                    "Downloading the image set from platform storage"
                    if upload.content_type == IMAGE_DATASET_TYPE
                    else "Downloading the source video from platform storage",
                    force=True,
                )
                self._timing_phase(job_id, "source_download")
                source = external_io.download_source(job_id, job_dir / "source")
            pipeline_script = self.settings.worldmirror_pipeline_script.resolve()
            if not pipeline_script.is_file():
                raise PipelineError(f"pipeline script not found: {pipeline_script}")
            environment = os.environ.copy()
            environment.update(
                {
                    "GPU": str(self.settings.worker_gpu_id),
                    "FPS": str(preset.fps),
                    "ITERATIONS": str(preset.iterations),
                    "WORLDMIRROR_PYTHON": str(self.settings.worldmirror_python),
                    "WORLDMIRROR_REPO": str(self.settings.worldmirror_repo),
                    "WORLDMIRROR_MODEL_ROOT": str(self.settings.worldmirror_model_root),
                    "GPUS": self.settings.scene_gpus,
                    "SCENE_GPU_LOCK_FILE": str(self.settings.scene_gpu_lock_file),
                    "WORKER_GPU_POOL": self.settings.worker_gpu_pool,
                    "ROTATION": job.orientation,
                    "JOB_ID": job.id,
                }
            )
            if hasattr(preset, "quality"):
                environment["OOOSPLAT_QUALITY"] = preset.quality
            if self.settings.runtime_resource_limits_enabled:
                from .ooosplat_experiment import queue_directory

                environment.update(
                    SPLAT_RUNTIME_RESOURCE_ROOT=str(self.settings.data_root / "runtime-resources"),
                    SPLAT_RUNTIME_SFM_SLOTS=str(self.settings.runtime_sfm_slots),
                    SPLAT_RUNTIME_SFM_THREADS=str(self.settings.runtime_sfm_threads),
                    SPLAT_RUNTIME_DOWNLOAD_SLOTS=str(self.settings.runtime_download_slots),
                    SPLAT_RUNTIME_PRIORITY_NS=str(int(job.created_at.timestamp() * 1e9)),
                    SPLAT_RUNTIME_TIMING_DB=str(queue_directory(self.settings).parent / "queue.db"),
                )
            if environment.get("SPLAT_PHASE_SOCKET"):
                # U1 owns the CPU and GPU budgets. Do not queue a second time
                # inside a granted BA stage or constrain the entire worker to one GPU.
                environment.pop("SPLAT_RUNTIME_RESOURCE_ROOT", None)
                environment["SPLAT_RUNTIME_SFM_THREADS"] = os.environ["SPLAT_RUNTIME_SFM_THREADS"]
            command = ["bash", str(pipeline_script), str(source), str(job_dir)]
            request = external_io.request_for_job(job_id) if external_job else None
            retain_recapture = self.settings.recapture_enabled and (
                request is None or request.result_transport == "http"
            )
            # Never inherit a cache opt-in from the worker host. Only a retained
            # initial reconstruction needs a second, SIFT-compatible map.
            build_cache = retain_recapture and (request is None or request.recapture is None)
            environment["OOOSPLAT_BUILD_RECAPTURE_CACHE"] = "1" if build_cache else "0"
            if request is not None and request.recapture is not None:
                from .recapture_cache import validate_selection

                validate_selection(self.settings, request.recapture, require_current=False)
                command = [
                    "bash", str(Path(pipeline_script).parent / "run_recapture.sh"),
                    str(source), str(job_dir),
                ]
                environment["SPLAT_RECAPTURE_REQUEST"] = request.recapture.model_dump_json()
            if retain_recapture:
                environment["SPLAT_RECAPTURE_STORAGE"] = str(self.settings.data_root)
                environment["SPLAT_RECAPTURE_DRIVER"] = str(self.settings.recapture_driver)
                environment["SPLAT_RECAPTURE_ENGINES"] = str(self.settings.recapture_engines)
            log_path = job_dir / "logs" / "worker-pipeline.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._timing_phase(job_id, "frame_selection")
            self._run_pipeline_process(job_id, command, environment, log_path, preset.iterations)
            if self._is_cancelled(job_id):
                raise JobCancelled("job cancelled by user")
            if retain_recapture:
                from .recapture_cache import stage

                stage(self.settings, job_id, job_dir,
                    dataset_id=int(request.dataset_id) if request else None,
                    platform_job_id=request.job_id if request else None,
                    sequence=job.created_at.timestamp(), selection=request.recapture if request else None)
            self._publish_artifacts(job_id, job_dir, job.preset, preset)
            if retain_recapture:
                from .recapture_cache import promote

                try:
                    promote(self.settings, job_id)
                except (OSError, ValueError, KeyError) as cache_error:
                    # The model was already delivered. Never send a contradictory
                    # failed callback; keep its full workspace and prior index.
                    (job_dir / "cache-index-error.log").write_text(str(cache_error))
            session, completed_job = self._with_job(job_id)
            try:
                completed_job.status = "completed"
                completed_job.stage = "completed"
                completed_job.progress = 100.0
                completed_job.stage_progress = 100.0
                completed_job.process_pid = None
                completed_job.completed_at = utcnow()
                append_event(
                    session,
                    completed_job,
                    stage="completed",
                    progress=100.0,
                    stage_progress=100.0,
                    message="Reconstruction complete and published",
                    kind="stage",
                )
                session.commit()
            finally:
                session.close()
            if external_job and job_dir is not None and not self.settings.recapture_enabled:
                from .publication_cleanup import schedule
                if request is not None:
                    schedule(self.settings, self.session_factory, job_id, request.result_transport)
            return {"job_id": job_id, "status": "completed", "preset": asdict(preset)}
        except JobCancelled:
            if external_job:
                try:
                    external_io.callback_failure(
                        job_id,
                        ExternalProtocolError("job cancelled by operator", "CANCELLED"),
                    )
                except Exception:
                    pass
            session, cancelled_job = self._with_job(job_id)
            try:
                cancelled_job.status = "cancelled"
                cancelled_job.stage = "cancelled"
                cancelled_job.process_pid = None
                cancelled_job.completed_at = utcnow()
                if cancelled_job.external_job is not None:
                    cancelled_job.external_job.status = "cancelled"
                    cancelled_job.external_job.request_json = None
                append_event(
                    session,
                    cancelled_job,
                    stage="cancelled",
                    progress=cancelled_job.progress,
                    message="The reconstruction job was cancelled safely",
                    kind="stage",
                    level="warning",
                )
                session.commit()
            finally:
                session.close()
            if external_job and job_dir is not None and not self.settings.recapture_enabled:
                external_io.purge_workspace(job_dir)
            return {"job_id": job_id, "status": "cancelled"}
        except Exception as exc:
            preserve_publication = bool(
                external_job
                and job_dir is not None
                and (job_dir / "publish-recovery.json").is_file()
            )
            diagnostics_saved = False
            if job_dir is not None and job_dir.is_dir():
                try:
                    preserve_failure_diagnostics(job_dir, job_id, self._last_stage, exc)
                    diagnostics_saved = True
                except OSError:
                    pass  # Never erase original evidence if archival fails.
            if external_job and not isinstance(exc, ExternalCallbackDeliveryError):
                try:
                    external_io.callback_failure(
                        job_id,
                        exc,
                        preserve_request=preserve_publication,
                        stage=self._last_stage,
                    )
                except Exception:
                    pass
            session, failed_job = self._with_job(job_id)
            try:
                failed_job.status = "failed"
                failed_job.stage = "failed"
                failed_job.process_pid = None
                failed_job.error_code = reconstruction_error(
                    getattr(exc, "code", None), exc, self._last_stage
                )["code"]
                failed_job.error_message = clean_output(str(exc))[-4000:]
                failed_job.completed_at = utcnow()
                append_event(
                    session,
                    failed_job,
                    stage="failed",
                    progress=failed_job.progress,
                    message=failed_job.error_message or "pipeline failed",
                    kind="stage",
                    level="error",
                )
                if preserve_publication:
                    append_event(
                        session,
                        failed_job,
                        stage="failed",
                        progress=failed_job.progress,
                        message="The upload or callback failed. The model and preview are retained and can be uploaded without retraining.",
                        kind="log",
                        level="warning",
                    )
                session.commit()
            finally:
                session.close()
            if (
                external_job and job_dir is not None and not preserve_publication
                and diagnostics_saved and not self.settings.recapture_enabled
            ):
                external_io.purge_workspace(job_dir, preserve_failure_logs=True)
            raise
