from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Orientation(str, Enum):
    auto = "auto"
    degrees_0 = "0"
    degrees_90 = "90"
    degrees_180 = "180"
    degrees_270 = "270"


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UploadCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0)
    content_type: str = Field(default="video/mp4", min_length=1, max_length=128)
    sha256: str | None = None

    @field_validator("filename")
    @classmethod
    def validate_plain_filename(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or normalized in {".", ".."}:
            raise ValueError("filename is empty")
        if "/" in normalized or "\\" in normalized or "\x00" in normalized:
            raise ValueError("filename must not contain a path")
        return normalized

    @field_validator("sha256")
    @classmethod
    def validate_sha256(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.lower().strip()
        if len(normalized) != 64 or any(c not in "0123456789abcdef" for c in normalized):
            raise ValueError("sha256 must be 64 hexadecimal characters")
        return normalized


class UploadRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    size_bytes: int
    received_bytes: int
    content_type: str
    status: str
    sha256: str | None = None
    tus_endpoint: str | None = None
    tus_metadata: dict[str, str] | None = None
    probe: dict | None = None
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None


class JobCreate(BaseModel):
    upload_id: str = Field(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")
    orientation: Orientation = Orientation.auto
    quality: Literal["fast", "balanced", "high"] = "balanced"


class QualitySelection(BaseModel):
    quality: Literal["fast", "balanced", "high"] = "balanced"


class ImageDatasetImport(BaseModel):
    relative_path: str = Field(min_length=1, max_length=1024)
    name: str = Field(min_length=1, max_length=200, pattern=r"^[\w .-]+$")


class ArtifactRead(BaseModel):
    id: str
    kind: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    download_url: str


class ArtifactAccessRead(BaseModel):
    url: str
    expires_in: int


class RenderedImagesRead(BaseModel):
    count: int


class RenderedImageRead(BaseModel):
    index: int
    count: int
    image_name: str
    data_url: str


class ReconstructionResultRead(BaseModel):
    algorithm_path: Literal[
        "worldmirror_sfm", "sfm_only", "native_worldmirror"
    ]
    algorithm: str
    validation_scope: Literal["real_sfm_views", "worldmirror_views", "fitted_training_views"]
    psnr: float | None = None
    ssim: float | None = None
    lpips: float | None = None
    training_views: int | None = None
    input_images: int | None = None
    sfm_registered_images: int | None = None
    sfm_registration_ratio: float | None = None
    alignment_inliers: int | None = None
    gaussians: int | None = None
    elapsed_seconds: float | None = None


class ProcessingPhaseRead(BaseModel):
    stage: str
    label: str


class ProcessingStageRead(ProcessingPhaseRead):
    processing_seconds: float = Field(ge=0)


class JobTimingRead(BaseModel):
    schema_version: Literal[2] = 2
    processing_seconds: float | None = None
    waiting_seconds: float | None = None
    total_seconds: float
    basis: Literal["stage_interval_union", "unavailable"] = "unavailable"
    stages: list[ProcessingStageRead] = Field(default_factory=list)
    current_phase: ProcessingPhaseRead | None = None


class JobRead(BaseModel):
    id: str
    input_name: str | None = None
    input_kind: Literal["video", "images"] = "video"
    upload_id: str
    retry_of_job_id: str | None
    preset: str
    quality: Literal["fast", "balanced", "high"] = "balanced"
    orientation: str
    status: str
    stage: str
    stage_label: str | None = None
    progress: float
    stage_progress: float | None
    gpu_index: int | None
    cancel_requested: bool
    error_code: str | None
    error_message: str | None
    error_display_code: str | None = None
    error_retryable: bool | None = None
    warning_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    artifacts: list[ArtifactRead] = Field(default_factory=list)
    result_summary: ReconstructionResultRead | None = None
    timing: JobTimingRead | None = None


class JobDeleteRead(BaseModel):
    deleted_job_ids: list[str]
    deleted_upload_id: str
    freed_bytes: int = Field(ge=0)
    storage_cleanup_pending: bool = False


class AdminJobRead(JobRead):
    owner: str
    source: Literal["local", "platform"]
    platform_job_id: str | None = None
    platform_dataset_id: str | None = None
    platform_dataset_name: str | None = None
    callback_status: str | None = None


class EventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sequence: int
    kind: str
    level: str
    stage: str
    progress: float
    stage_progress: float | None
    message: str
    created_at: datetime


class HealthRead(BaseModel):
    status: str
    database: str | None = None
    queue: str | None = None


class ExternalAlgorithm(BaseModel):
    profile: Literal["scene_reconstruction_v1"] = "scene_reconstruction_v1"
    rotation: Literal["auto"] = "auto"
    quality: Literal["fast", "balanced", "high"] = "balanced"


class ExternalSourceFile(BaseModel):
    role: str
    relative_path: str
    content_type: str
    file_size: int = Field(gt=0)
    content_md5: str
    required: bool

    @field_validator("content_md5")
    @classmethod
    def validate_md5(cls, value: str) -> str:
        normalized = value.lower().strip()
        if len(normalized) != 32 or any(c not in "0123456789abcdef" for c in normalized):
            raise ValueError("content_md5 must be 32 hexadecimal characters")
        return normalized


class ExternalFileDescriptor(ExternalSourceFile):
    object_key: str
    url: str
    method: str
    headers: dict[str, str] = Field(default_factory=dict)


class ExternalInput(BaseModel):
    type: Literal["presigned_get_files"]
    files: list[ExternalFileDescriptor]


class ExternalTicketFile(ExternalSourceFile):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ExternalTicketInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    type: Literal["job_download_ticket"]
    token: str = Field(min_length=1, max_length=8192, pattern=r"^[!-~]+$", repr=False)
    files: list[ExternalTicketFile]


class ExternalEndpoint(BaseModel):
    url: str
    method: str
    headers: dict[str, str] = Field(default_factory=dict)


class ExternalRecapture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_job_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    source_dataset_id: int = Field(gt=0)
    model_condition: Literal["good", "appearance", "geometry", "unsure"] = "good"
    camera_relation: Literal["same", "different", "unsure"] = "unsure"


class ExternalJobRequest(BaseModel):
    job_id: str = Field(min_length=1, max_length=255)
    dataset_id: int
    dataset_name: str = Field(min_length=1, max_length=255)
    source_type: Literal["three_dgs"]
    source_format: Literal["video_mp4", "image_zip"]
    algorithm: ExternalAlgorithm = Field(default_factory=ExternalAlgorithm)
    recapture: ExternalRecapture | None = None
    expires_at: datetime | None = None
    input: Annotated[ExternalInput | ExternalTicketInput, Field(discriminator="type")]
    upload: ExternalEndpoint
    callback: ExternalEndpoint
    result_transport: Literal["http", "rocketmq"] = "http"

    @model_validator(mode="after")
    def validate_download_contract(self):
        if isinstance(self.input, ExternalTicketInput):
            if self.expires_at is not None or self.result_transport != "rocketmq":
                raise ValueError("Source tickets require RocketMQ and no direct-link expiry")
        elif self.expires_at is None:
            raise ValueError("Pre-signed source URLs require expires_at")
        return self

    @property
    def dataset_key(self) -> str:
        if self.result_transport == "rocketmq":
            return f"4dlabs:{self.dataset_id}"
        return str(self.dataset_id)


class ExternalAcceptError(BaseModel):
    code: str
    message: str
    display_code: str | None = None
    retryable: bool | None = None


class ExternalAcceptRead(BaseModel):
    accepted: bool
    external_job_id: str | None = None
    message: str | None = None
    error: ExternalAcceptError | None = None


class ExternalProgressRead(BaseModel):
    """Server-to-server snapshot; never include signed URLs or source paths."""

    job_id: str
    dataset_id: int
    external_job_id: str
    status: str
    stage: str
    stage_label: str | None = None
    progress: float
    stage_progress: float | None
    gpu_index: int | None
    quality: Literal["fast", "balanced", "high"]
    processing_seconds: float | None
    timing: JobTimingRead | None
    error_code: str | None
    error_message: str | None
    error_display_code: str | None = None
    error_retryable: bool | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class ExternalCancelRequest(BaseModel):
    job_id: str = Field(min_length=1, max_length=255)
    dataset_id: int
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("job_id", "reason")
    @classmethod
    def reject_blank_values(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized


class ExternalCancelRead(BaseModel):
    accepted: bool
    job_id: str
    dataset_id: int
    external_job_id: str
    status: Literal["cancel_requested", "cancelled", "completed", "failed"]
    message: str


class PlatformProcessingStartRead(BaseModel):
    accepted: bool
    platform_job_id: str | None = None
    external_job_id: str | None = None
    message: str | None = None
    error: ExternalAcceptError | None = None
