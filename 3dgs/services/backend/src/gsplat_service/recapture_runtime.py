"""Isolated, authenticated-algorithm-API job runner for upstream Reshoot v2.

No production queue/database is changed. Each accepted preflight creates a new
project; original project bytes are verified before and after native execution.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .media import sha256_file
from .public_errors import reconstruction_error
from .recapture_policy import ModelCondition, resolve_plan

IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,128}\Z")
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}


def save(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temporary.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)


def read(path: Path) -> Any:
    return json.loads(path.read_text())


def within(path: Path, root: Path) -> Path:
    resolved = path.resolve(strict=True)
    if resolved == root.resolve() or not resolved.is_relative_to(root.resolve()):
        raise ValueError("path is outside the configured private scope")
    return resolved


def source_inventory(root: Path) -> dict:
    """Content, not just mtime: preserve all files of the selected old project."""
    entries = {}
    inodes = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            # Existing main video projects use this one native cache alias.
            # Inventory its target without following it or copying unrelated
            # host files; arbitrary, external and cyclic links remain rejected.
            relative = str(path.relative_to(root))
            if (
                relative != "work/colmap/splatcapture-two-level/input"
                or path.resolve(strict=True) != root.resolve() / "work/colmap_frames"
            ):
                raise ValueError("source project contains an unapproved symbolic link")
            entries[relative] = {"native_cache_alias": "work/colmap_frames"}
            continue
        if not path.is_file():
            continue
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        digest = inodes.get(identity)
        if digest is None:
            digest = sha256_file(path)
            inodes[identity] = digest
        entries[str(path.relative_to(root))] = {"bytes": stat.st_size, "sha256": digest}
    if not {"project.json", "state.json"}.issubset(entries):
        raise ValueError("source is not a complete native project")
    encoded = json.dumps(entries, sort_keys=True).encode()
    return {"files": entries, "identity": hashlib.sha256(encoded).hexdigest()}


def execution_identity(settings) -> str:
    """Bind native programs, Python adapters and explicit execution config.

    A driver-only hash cannot detect a changed frame-inventory adapter.
    """
    paths = {settings.driver.resolve(strict=True)}
    for relative in ("ffmpeg", "ffprobe", "linux/colmap/bin/colmap", "linux/brush/brush_app"):
        path = (settings.engine_dir / relative).resolve(strict=True)
        paths.add(path)
        if path.suffix == ".py":
            paths.update(path.parent.glob("*.py"))
        elif path.stat().st_size <= 65536 and path.read_bytes().startswith(b"#!"):
            # Our isolated engine pack uses small Bash launchers, not only
            # symlinks to Python. Pin their actual adapters and helper modules
            # as well; hashing an unchanged launcher alone misses code drift.
            for line in path.read_text().splitlines():
                if not line.startswith("exec "):
                    continue
                for argument in shlex.split(line):
                    target = Path(argument)
                    if target.is_absolute() and target.suffix == ".py":
                        target = target.resolve(strict=True)
                        paths.update(target.parent.glob("*.py"))
    from .recapture_resources import VOCABULARY_PATH

    vocabulary = settings.engine_dir / "linux/colmap" / VOCABULARY_PATH
    if vocabulary.is_file():
        paths.add(vocabulary.resolve(strict=True))
    entries = {str(p): sha256_file(p) for p in sorted(paths)}
    payload = {"files": entries, "environment": settings.engine_environment,
        "retrieval_cache": str(settings.retrieval_cache) if settings.retrieval_cache else None}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class RecaptureSettings:
    root: Path
    source_root: Path
    sources_manifest: Path
    driver: Path
    engine_dir: Path
    token: str = field(repr=False)
    gpu_locks: Path = Path("/data1/3dgs/3dgs_app/stage5/gpu-locks")
    gpus: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6, 7)
    workers: int = 1
    max_upload_bytes: int = 32 * 1024**3
    preflight_ttl_seconds: int = 1800
    inspection_timeout_seconds: int = 1860
    native_timeout_seconds: int = 24 * 3600
    retrieval_cache: Path | None = None
    engine_environment: dict[str, str] = field(default_factory=dict, repr=False)

    def validate(self) -> None:
        if not self.root.is_absolute() or self.root == Path("/"):
            raise ValueError("an explicit private data root is required")
        if not self.token or len(self.token) < 24:
            raise ValueError("an explicit strong API token is required")
        if (
            not self.gpus
            or len(set(self.gpus)) != len(self.gpus)
            or any(g not in range(8) for g in self.gpus)
        ):
            raise ValueError("only distinct GPUs from 0 through 7 are permitted")
        if not 1 <= self.workers <= len(self.gpus):
            raise ValueError("invalid recapture worker count")
        if not 1 <= self.inspection_timeout_seconds <= 24 * 3600:
            raise ValueError("invalid native inspection deadline")
        if self.retrieval_cache is not None:
            path = self.retrieval_cache.resolve()
            if not self.retrieval_cache.is_absolute() or not any(
                path != parent.resolve() and path.is_relative_to(parent.resolve())
                for parent in (self.source_root, self.root.parent)
            ):
                raise ValueError("retrieval cache must remain in the private runtime/source scope")


class RecaptureManager:
    def __init__(self, settings: RecaptureSettings, *, lease_factory=None):
        settings.validate()
        self.settings = settings
        self.guard = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=settings.workers, thread_name_prefix="recapture")
        self.lease_factory = lease_factory or self.gpu_lease
        self.processes: dict[str, subprocess.Popen] = {}
        self.futures: dict[str, Any] = {}
        self.instance_lock = None

    def start(self) -> None:
        for folder in ("uploads", "preflights", "jobs", "native-config", "native-cache"):
            (self.settings.root / folder).mkdir(parents=True, exist_ok=True)
        self.instance_lock = (self.settings.root / "api-instance.lock").open("a")
        fcntl.flock(self.instance_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for state_file in (self.settings.root / "jobs").glob("*/state.json"):
            state = read(state_file)
            if state["status"] not in TERMINAL:
                state.update(
                    status="interrupted",
                    stage="interrupted",
                    error_code="API_RESTARTED",
                    error=(
                        "Previous execution must be inspected or cancelled; "
                        "it was not automatically restarted"
                    ),
                )
                save(state_file, state)

    def close(self) -> None:
        for job_id in list(self.futures):
            if self.state(job_id)["status"] not in TERMINAL:
                self.cancel(job_id)
        self.pool.shutdown(wait=True, cancel_futures=False)
        if self.instance_lock is not None:
            self.instance_lock.close()

    def source_path(self, source_id: str) -> Path:
        if not IDENTIFIER.fullmatch(source_id):
            raise ValueError("invalid source_id")
        entry = read(self.settings.sources_manifest).get(source_id)
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise KeyError("source not registered")
        if entry.get("job_id") and self.state(entry["job_id"])["status"] != "completed":
            raise ValueError("derived source has not been durably published")
        path = Path(entry["path"]).resolve(strict=True)
        scope = self.settings.root / "jobs" if entry.get("job_id") else self.settings.source_root
        return within(path, scope)

    def list_sources(self) -> list[dict]:
        return [
            {"source_id": key, "name": value.get("name", key)}
            for key, value in read(self.settings.sources_manifest).items()
            if IDENTIFIER.fullmatch(key)
            and (not value.get("job_id") or self.state(value["job_id"])["status"] == "completed")
        ]

    def upload_path(self, upload_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
            raise ValueError("invalid upload_id")
        receipt = read(self.settings.root / "uploads" / upload_id / "upload.json")
        return within(Path(receipt["input"]), self.settings.root / "uploads" / upload_id)

    def video_provenance(self, upload_id: str) -> dict:
        """Only server-prepared uploads can opt into video-frame grouping.

        The public upload endpoint never accepts this field. Pin the private
        inventory through inspection/admission/run just like input bytes.
        """
        directory = self.settings.root / "uploads" / upload_id
        upload = read(directory / "upload.json")
        path = upload.get("selected_video_manifest")
        if path is None:
            return {}
        manifest = within(Path(path), directory)
        if Path(path).is_symlink() or not manifest.is_file():
            raise ValueError("invalid private video frame provenance")
        return {"selected_video_manifest": str(manifest), "sha256": sha256_file(manifest)}

    def native_environment(self, gpu: int | None = None, *, operation: Path) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.lower() not in {"http_proxy", "https_proxy", "all_proxy"}
            and not k.startswith("OOOSPLAT_")
            and not k.startswith("SPLATCAPTURE_RECAPTURE_")
        }
        env.update(self.settings.engine_environment)
        # Upstream's catalog mutex is per-process. Never share a catalog between
        # concurrent HTTP preflights or independent native training processes.
        catalog = self.settings.root / "native-config" / operation.relative_to(self.settings.root)
        catalog.mkdir(parents=True, exist_ok=True)
        env.update(
            XDG_DATA_HOME=str(catalog),
            XDG_CONFIG_HOME=str(catalog),
            XDG_CACHE_HOME=str(self.settings.root / "native-cache"),
            SPLATCAPTURE_RECAPTURE_DATA_ROOT=str(self.settings.root),
            SPLATCAPTURE_RECAPTURE_SOURCE_ROOT=os.pathsep.join(
                (str(self.settings.source_root), str(self.settings.root / "jobs"))
            ),
            OMP_NUM_THREADS="4",
            OPENBLAS_NUM_THREADS="1",
        )
        if gpu is not None:
            env.update(GPU=str(gpu), CUDA_VISIBLE_DEVICES=str(gpu), CUDA_DEVICE_ORDER="PCI_BUS_ID")
        return env

    def inspect_native(self, request: dict, directory: Path) -> dict:
        if not self.settings.driver.is_file():
            raise RuntimeError("native recapture driver is not installed")
        save(directory / "inspect-request.json", request)
        with (directory / "inspect.log").open("x") as log:
            try:
                process = subprocess.run(
                    [str(self.settings.driver), str(directory / "inspect-request.json")],
                    env=self.native_environment(operation=directory),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=self.settings.inspection_timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired as error:
                raise RuntimeError(
                    "native input inspection timed out; diagnostics retained, no job admitted"
                ) from error
        result = None
        for line in (directory / "inspect.log").read_text().splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("kind") == "inspection":
                result = event
        if process.returncode:
            raise ValueError(
                "native inspection rejected the source or new input; inspect.log retained"
            )
        if result is None:
            raise RuntimeError("native source inspection returned no verified result")
        return result

    def preflight(self, options: dict) -> dict:
        base = self.source_path(options["source_id"])
        new_input = self.upload_path(options["upload_id"])
        identity = uuid.uuid4().hex
        directory = self.settings.root / "preflights" / identity
        directory.mkdir()
        inventory = source_inventory(base)
        save(directory / "source-inventory.json", inventory)
        executable_identity = execution_identity(self.settings)
        request = {
            "action": "inspect",
            "base_project": str(base),
            "new_input": str(new_input),
            "engine_dir": str(self.settings.engine_dir),
            "quality": options["quality"],
        }
        provenance = self.video_provenance(options["upload_id"])
        if provenance:
            request["selected_video_manifest"] = provenance["selected_video_manifest"]
        inspected = self.inspect_native(request, directory)
        source, incoming = inspected["source"], inspected["input"]
        if not source.get("eligible") or not incoming or not incoming.get("compatible"):
            raise ValueError("source or incoming projection is not eligible for recapture")
        if source_inventory(base) != inventory:
            raise ValueError("source changed during preflight")
        if execution_identity(self.settings) != executable_identity:
            raise ValueError("execution environment changed during preflight")
        if self.video_provenance(options["upload_id"]) != provenance:
            raise ValueError("video frame provenance changed during preflight")
        plan = resolve_plan(
            ModelCondition(options["model_condition"]),
            incremental_available=True,
            trusted_unedited_ply_available=bool(source["warmAvailable"]),
        )
        receipt = dict(
            preflight_id=identity,
            options=options,
            base=str(base),
            input=str(new_input),
            source_identity=source["sourceIdentity"],
            input_identity=incoming["sourceIdentity"],
            source_inventory_identity=inventory["identity"],
            created_at=time.time(),
            expected_plan=plan.__dict__,
            native_inspection=inspected,
            native_driver_sha256=sha256_file(self.settings.driver),
            execution_identity=executable_identity,
            video_provenance=provenance,
        )
        save(directory / "receipt.json", receipt)
        return {key: receipt[key] for key in ("preflight_id", "expected_plan", "created_at")} | {
            "source": source,
            "new_input": incoming,
            "expires_in_seconds": self.settings.preflight_ttl_seconds,
        }

    def create_job(self, job_id: str, preflight_id: str) -> dict:
        if not IDENTIFIER.fullmatch(job_id) or not re.fullmatch(r"[0-9a-f]{32}", preflight_id):
            raise ValueError("invalid job_id or preflight_id")
        with self.guard:
            directory = self.settings.root / "jobs" / job_id
            if directory.exists():
                existing = self.state(job_id)
                if existing["preflight_id"] != preflight_id:
                    raise ValueError("job_id already belongs to another request")
                return self.public_state(existing)
            path = self.settings.root / "preflights" / preflight_id / "receipt.json"
            receipt = read(path)
            provenance = self.video_provenance(receipt["options"]["upload_id"])
            if provenance != receipt.get("video_provenance", {}):
                raise ValueError("video frame provenance changed after preflight")
            if sha256_file(self.settings.driver) != receipt["native_driver_sha256"]:
                raise ValueError("native driver changed after preflight; inspect again")
            if execution_identity(self.settings) != receipt["execution_identity"]:
                raise ValueError("native engine/adapters changed after preflight; inspect again")
            if time.time() - receipt["created_at"] > self.settings.preflight_ttl_seconds:
                raise ValueError("preflight expired; inspect the inputs again")
            if receipt.get("job_id"):
                raise ValueError("preflight already accepted for another job")
            directory.mkdir()
            state = dict(
                job_id=job_id,
                preflight_id=preflight_id,
                source_id=receipt["options"]["source_id"],
                status="queued",
                stage="queued",
                progress=0.0,
                stage_progress=0.0,
                created_at=time.time(),
                started_at=None,
                completed_at=None,
                processing_seconds=0.0,
                queue_wait_seconds=0.0,
                cancel_requested=False,
                expected_plan=receipt["expected_plan"],
                artifacts=[],
            )
            state["queue_started_at"] = state["created_at"]
            save(directory / "state.json", state)
            receipt["job_id"] = job_id
            save(path, receipt)
            self.futures[job_id] = self.pool.submit(self.execute, job_id, receipt)
            return self.public_state(state)

    def state(self, job_id: str) -> dict:
        if not IDENTIFIER.fullmatch(job_id):
            raise ValueError("invalid job_id")
        return read(self.settings.root / "jobs" / job_id / "state.json")

    def update(self, job_id: str, **fields) -> dict:
        with self.guard:
            state = self.state(job_id)
            state.update(fields, updated_at=time.time())
            save(self.settings.root / "jobs" / job_id / "state.json", state)
            return state

    def public_state(self, state: dict) -> dict:
        result = {
            key: value
            for key, value in state.items()
            if key
            not in {
                "process_pid",
                "native_result",
                "artifact_path",
                "native_project",
                "processing_base_seconds",
                "queue_started_at",
                "error",
            }
        }
        if state["status"] in {"failed", "interrupted", "cancelled"}:
            failure = reconstruction_error(state.get("error_code") or (
                "CANCELLED" if state["status"] == "cancelled" else "RECAPTURE_FAILED"
            ))
            result["error"] = failure["message"]
            result["error_display_code"] = failure["display_code"]
            result["error_retryable"] = failure["retryable"]
        else:
            result["error"] = None
        if state["status"] == "running" and state.get("started_at"):
            result["processing_seconds"] = (
                state.get("processing_base_seconds", 0.0) + time.time() - state["started_at"]
            )
        if state["status"] == "queued" and state.get("queue_started_at"):
            result["queue_wait_seconds"] = (
                state["queue_wait_seconds"] + time.time() - state["queue_started_at"]
            )
        return result

    @contextlib.contextmanager
    def gpu_lease(self, job_id: str):
        started = time.monotonic()
        while time.monotonic() - started < 6 * 3600:
            if self.state(job_id)["cancel_requested"]:
                raise InterruptedError("cancelled while waiting for a GPU")
            for gpu in self.settings.gpus:
                handle = (self.settings.gpu_locks / f"gpu-{gpu}.lock").open("a")
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    free = int(
                        subprocess.check_output(
                            [
                                "nvidia-smi",
                                "-i",
                                str(gpu),
                                "--query-gpu=memory.free",
                                "--format=csv,noheader,nounits",
                            ],
                            text=True,
                        ).strip()
                    )
                    if free < 30000:
                        raise BlockingIOError("another GPU owner has insufficient free memory")
                except BlockingIOError:
                    handle.close()
                    continue
                except BaseException:
                    handle.close()
                    raise
                try:
                    yield gpu
                finally:
                    handle.close()
                return
            time.sleep(1)
        raise TimeoutError("timed out waiting for an authorized GPU")

    def cancel(self, job_id: str) -> dict:
        with self.guard:
            state = self.state(job_id)
            if state["status"] in TERMINAL and state["status"] != "interrupted":
                return self.public_state(state)
            if state["status"] == "interrupted":
                pid = self.owned_pid(job_id, state)
                if pid is None:
                    return self.public_state(
                        self.update(
                            job_id,
                            status="cancelled",
                            stage="cancelled",
                            cancel_requested=True,
                            completed_at=time.time(),
                        )
                    )
                os.kill(pid, signal.SIGTERM)
                self.update(job_id, status="running", stage="cancelling", cancel_requested=True)
                self.futures[job_id] = self.pool.submit(self.finish_interrupted_cancel, job_id, pid)
                return self.public_state(self.state(job_id))
            state = self.update(job_id, cancel_requested=True, stage="cancelling")
            process = self.processes.get(job_id)
            if process and process.poll() is None:
                process.terminate()  # The native core cancels all its owned children.
            return self.public_state(state)

    def owned_pid(self, job_id: str, state: dict) -> int | None:
        pid = state.get("process_pid")
        if not isinstance(pid, int) or pid <= 1:
            return None
        try:
            arguments = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            request = str(self.settings.root / "jobs" / job_id / "native-request.json").encode()
            if str(self.settings.driver).encode() in arguments and request in arguments:
                return pid
        except (FileNotFoundError, ProcessLookupError):
            pass
        return None

    def finish_interrupted_cancel(self, job_id: str, pid: int) -> None:
        until = time.monotonic() + 15
        while time.monotonic() < until and self.owned_pid(job_id, self.state(job_id)) == pid:
            time.sleep(0.2)
        if self.owned_pid(job_id, self.state(job_id)) == pid:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        self.update(job_id, status="cancelled", stage="cancelled", completed_at=time.time())

    def stop_native(self, job_id: str) -> None:
        """Drain native engine cleanup BEFORE releasing this job's GPU lease."""
        with self.guard:
            process = self.processes.get(job_id)
        if process is None or process.poll() is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)

    def execute(self, job_id: str, receipt: dict) -> None:
        directory = self.settings.root / "jobs" / job_id
        started = None
        processing_before_native = 0.0
        process = None
        base = None
        original = None
        monitor_stop = threading.Event()
        expired = threading.Event()
        try:
            if self.state(job_id)["cancel_requested"]:
                raise InterruptedError("cancelled before execution")
            started = time.monotonic()
            pool_wait = time.time() - self.state(job_id)["created_at"]
            self.update(
                job_id,
                status="running",
                stage="verifying_source",
                started_at=time.time(),
                processing_base_seconds=0.0,
                queue_started_at=None,
                queue_wait_seconds=pool_wait,
            )
            original = read(
                self.settings.root
                / "preflights"
                / receipt["preflight_id"]
                / "source-inventory.json"
            )
            if sha256_file(self.settings.driver) != receipt["native_driver_sha256"]:
                raise ValueError("ENGINE_CHANGED: native driver changed after admission")
            if execution_identity(self.settings) != receipt["execution_identity"]:
                raise ValueError("ENGINE_CHANGED: native engine/adapters changed after admission")
            base = Path(receipt["base"])
            if source_inventory(base) != original:
                raise ValueError("SOURCE_CHANGED: old project changed after preflight")
            processing_before_native = time.monotonic() - started
            started = None
            gpu_wait_start = time.monotonic()
            self.update(
                job_id,
                status="queued",
                stage="waiting_gpu",
                started_at=None,
                processing_seconds=processing_before_native,
                queue_started_at=time.time(),
            )
            with contextlib.ExitStack() as execution_scope:
                gpu = execution_scope.enter_context(self.lease_factory(job_id))
                # ExitStack is LIFO: the child finishes while the lease is still
                # held, including exceptions raised from the native log loop.
                execution_scope.callback(self.stop_native, job_id)
                if self.state(job_id)["cancel_requested"]:
                    raise InterruptedError("cancelled before native execution")
                started = time.monotonic()
                self.update(
                    job_id,
                    status="running",
                    stage="preparing",
                    started_at=time.time(),
                    queue_wait_seconds=pool_wait + time.monotonic() - gpu_wait_start,
                    queue_started_at=None,
                    processing_base_seconds=processing_before_native,
                    gpu=gpu,
                )
                output = directory / "projects"
                output.mkdir()
                options = receipt["options"]
                request = dict(
                    action="run",
                    base_project=receipt["base"],
                    new_input=receipt["input"],
                    output=str(output),
                    engine_dir=str(self.settings.engine_dir),
                    quality=options["quality"],
                    condition=options["model_condition"],
                    camera_relation=options["camera_relation"],
                    allow_fallback=options["allow_fallback"],
                    image_matching_strategy=options["image_matching_strategy"],
                    source_identity=receipt["source_identity"],
                    input_identity=receipt["input_identity"],
                )
                provenance = self.video_provenance(options["upload_id"])
                if provenance != receipt.get("video_provenance", {}):
                    raise ValueError("VIDEO_PROVENANCE_CHANGED: inspect the frames again")
                if provenance:
                    request["selected_video_manifest"] = provenance["selected_video_manifest"]
                save(directory / "native-request.json", request)
                result = None
                native_error = None
                with (directory / "native.log").open("x") as log:
                    environment = self.native_environment(gpu, operation=directory)
                    if self.settings.retrieval_cache is not None:
                        environment['SPLATCAPTURE_RECAPTURE_RETRIEVAL_CACHE'] = str(
                            self.settings.retrieval_cache
                        )
                        environment['SPLATCAPTURE_RECAPTURE_SOURCE_IDENTITY'] = receipt[
                            'source_inventory_identity'
                        ]
                        environment['SPLATCAPTURE_RECAPTURE_EXECUTION_IDENTITY'] = receipt[
                            'execution_identity'
                        ]
                    process = subprocess.Popen(
                        [str(self.settings.driver), str(directory / "native-request.json")],
                        env=environment,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                        start_new_session=True,
                    )
                    with self.guard:
                        self.processes[job_id] = process
                    self.update(job_id, process_pid=process.pid)

                    def monitor():
                        terminate_at = None
                        while not monitor_stop.wait(0.2) and process.poll() is None:
                            if time.monotonic() - started > self.settings.native_timeout_seconds:
                                expired.set()
                            if expired.is_set() or self.state(job_id)["cancel_requested"]:
                                if terminate_at is None:
                                    process.terminate()
                                    terminate_at = time.monotonic()
                                elif (
                                    time.monotonic() - terminate_at > 10 and process.poll() is None
                                ):
                                    os.killpg(process.pid, signal.SIGKILL)
                                    return

                    threading.Thread(
                        target=monitor, daemon=True, name=f"recapture-watch-{job_id}"
                    ).start()
                    for line in process.stdout:
                        log.write(line)
                        log.flush()
                        try:
                            value = json.loads(line)
                        except ValueError:
                            continue
                        if value.get("kind") == "event":
                            event = value["event"]
                            message = event.get("message", "")
                            if event.get("kind") == "log" and any(
                                marker in message
                                for marker in (
                                    "corrupted size vs. prev_size",
                                    "double free or corruption",
                                    "Fatal glibc error",
                                )
                            ):
                                raise RuntimeError("NATIVE_ENGINE_CRASH: " + message[:300])
                            verifying = event["stage"] == "completed" or event["progress"] >= 100
                            self.update(
                                job_id,
                                stage="verifying_result" if verifying else event["stage"],
                                progress=min(event["progress"], 99.9),
                                stage_progress=event.get("stageProgress"),
                                message=event["message"],
                                processing_seconds=processing_before_native
                                + time.monotonic()
                                - started,
                            )
                        elif value.get("kind") == "result":
                            result = value["result"]
                        elif value.get("kind") == "error":
                            native_error = value["error"]
                    returncode = process.wait(timeout=30)
                if self.state(job_id)["cancel_requested"]:
                    raise InterruptedError("cancelled during native execution")
                if expired.is_set():
                    raise TimeoutError("native recapture deadline exceeded")
                if returncode or result is None:
                    raise RuntimeError(
                        native_error or f"native recapture exited with status {returncode}"
                    )
                if source_inventory(base) != original:
                    raise ValueError(
                        "SOURCE_CHANGED: original project bytes changed during recapture"
                    )
                if execution_identity(self.settings) != receipt["execution_identity"]:
                    raise ValueError(
                        "ENGINE_CHANGED: native engine/adapters changed during execution"
                    )
                model = within(Path(result["finalPly"]), output)
                project = within(Path(result["projectPath"]), output)
                native_state = read(project / "state.json")
                recapture = native_state.get("reshoot") or {}
                recipe = recapture.get("recipe") or {}
                expected = {
                    key: receipt["expected_plan"][key] for key in ("reconstruction", "training")
                }
                if (
                    recipe.get("version") != 2
                    or recipe.get("normalParametersVersion") != 1
                    or recipe.get("options", {}).get("allowFallback")
                    is not options["allow_fallback"]
                    or recipe.get("initial") != expected
                ):
                    raise ValueError(
                        "RECIPE_MISMATCH: native recipe differs from the admitted request"
                    )
                if not options["allow_fallback"] and (
                    recipe.get("actual") != expected
                    or recipe.get("reconstructionFallbacks", 0)
                    or recipe.get("trainingFallbacks", 0)
                ):
                    raise ValueError("RECIPE_MISMATCH: unapproved native fallback")
                if any(
                    recipe.get(k, 0) not in (0, 1)
                    for k in ("reconstructionFallbacks", "trainingFallbacks")
                ):
                    raise ValueError("RECIPE_MISMATCH: repeated native fallback")
                new_registered = recapture.get("registeredReshootCount", 0)
                if new_registered < 1:
                    raise ValueError("NO_NEW_REGISTRATIONS: no new image was registered")
                if model.stat().st_size != result["fileSize"] or result["splatCount"] < 1:
                    raise ValueError("native output model is incomplete")
                model_sha = sha256_file(model)
                with self.guard:
                    if self.state(job_id)["cancel_requested"]:
                        raise InterruptedError("cancelled before publication")
                    derived_id = "recapture-" + hashlib.sha256(job_id.encode()).hexdigest()[:32]
                    sources = read(self.settings.sources_manifest)
                    if derived_id in sources and sources[derived_id].get("job_id") != job_id:
                        raise ValueError("derived source identifier already exists")
                    sources[derived_id] = {
                        "path": str(project),
                        "name": f"Recapture {job_id}",
                        "job_id": job_id,
                    }
                    save(self.settings.sources_manifest, sources)
                    self.update(
                        job_id,
                        status="completed",
                        stage="completed",
                        progress=100.0,
                        stage_progress=100.0,
                        completed_at=time.time(),
                        processing_seconds=processing_before_native + time.monotonic() - started,
                        source_unchanged=True,
                        derived_source_id=derived_id,
                        registered_new_images=new_registered,
                        registered_total_images=result["registeredImages"],
                        gaussians=result["splatCount"],
                        actual_plan=recipe.get("actual"),
                        recipe_version=recipe["version"],
                        normal_parameters_version=recipe["normalParametersVersion"],
                        camera_assignment=recipe.get("cameraAssignment"),
                        reconstruction_fallbacks=recipe.get("reconstructionFallbacks", 0),
                        training_fallbacks=recipe.get("trainingFallbacks", 0),
                        native_training_recipe=native_state.get("brushTraining"),
                        native_result=result,
                        native_project=str(project),
                        artifact_path=str(model),
                        artifacts=[
                            dict(
                                role="gaussian_ply",
                                filename="model.ply",
                                bytes=model.stat().st_size,
                                sha256=model_sha,
                            )
                        ],
                    )
        except BaseException as error:
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=10)
            cancelled = (
                isinstance(error, InterruptedError) or self.state(job_id)["cancel_requested"]
            )
            source_unchanged = None
            verify_started = time.monotonic()
            if base is not None and original is not None:
                try:
                    source_unchanged = source_inventory(base) == original
                except (ValueError, OSError):
                    source_unchanged = False
            if started is None:
                processing_before_native += time.monotonic() - verify_started
            code = "CANCELLED" if cancelled else "RECAPTURE_FAILED"
            if not cancelled and isinstance(error, TimeoutError):
                code = "PROCESSING_TIMEOUT"
            if not cancelled and str(error).startswith("SOURCE_CHANGED"):
                code = "SOURCE_CHANGED"
            if not cancelled and str(error).startswith("NO_NEW_REGISTRATIONS"):
                code = "NO_NEW_REGISTRATIONS"
            if not cancelled and str(error).startswith("NATIVE_ENGINE_CRASH"):
                code = "NATIVE_ENGINE_CRASH"
            self.update(
                job_id,
                status="cancelled" if cancelled else "failed",
                stage="cancelled" if cancelled else "failed",
                completed_at=time.time(),
                error_code=code,
                error=str(error),
                source_unchanged=source_unchanged,
                processing_seconds=processing_before_native
                + (time.monotonic() - started if started else 0.0),
            )
        finally:
            monitor_stop.set()
            with self.guard:
                self.processes.pop(job_id, None)
