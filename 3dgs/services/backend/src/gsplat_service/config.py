from __future__ import annotations

import shutil
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="GSPLAT_",
        extra="ignore",
    )

    environment: Literal["development", "test", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = 8765
    public_base_url: str = "http://127.0.0.1:8765"
    mobile_web_dir: Path | None = None
    mobile_cloud_web_enabled: bool = False
    recapture_enabled: bool = False
    recapture_driver: Path = Path("/data1/3dgs/toolchains/recapture-v2/splatcapture-recapture")
    recapture_engines: Path = Path("/data1/3dgs/toolchains/recapture-v2/engines")
    cors_origins: str = (
        "http://localhost:5173,capacitor://localhost,http://localhost,https://localhost"
    )

    database_url: str = "sqlite:///./gsplat-service.db"
    redis_url: str = "redis://127.0.0.1:6379/0"
    # Opt-in only; production keeps its existing Celery queue until acceptance.
    stage4_enabled: bool = False
    pin_pipeline_on_admission: bool = False
    scene_quality_profile: Literal["stage5", "ooosplat-hq"] = "stage5"
    scene_dense_refinement: Literal["official", "extended"] = "official"
    reconstruction_variant: Literal["stage4", "stage5"] = "stage4"
    stage4_poll_seconds: float = Field(default=2.0, ge=0.2, le=60)
    stage4_min_free_gpu_mib: int = Field(default=32768, ge=1024)
    stage4_min_free_ram_mib: int = Field(default=32768, ge=1024)
    stage4_min_free_disk_gib: int = Field(default=40, ge=1)
    stage4_upstream_backlog: int = Field(
        default=2, ge=0, le=20,
        description="Ready-training cap; 0 disables count cap, not disk/RAM/GPU safety checks",
    )
    # Explicit, fingerprint-bound exceptions for existing small resident services.
    # Legacy stage scheduler only; production whole-job admission ignores PID exceptions.
    stage4_shared_gpu_processes: str = "{}"

    jwt_secret: str = "development-only-change-me"
    jwt_ttl_minutes: int = 1440
    artifact_ticket_ttl_minutes: int = 15
    admin_username: str = "admin"
    admin_password: str = "change-me"
    auth_disabled: bool = False

    hook_secret: str = "development-hook-change-me"
    tus_public_url: str = "http://127.0.0.1:1080/uploads/files/"
    data_root: Path = Path("./.runtime")
    max_upload_bytes: int = 8 * 1024 * 1024 * 1024
    allowed_video_extensions: str = ".mp4,.mov,.m4v"
    image_dataset_import_root: Path | None = None

    worldmirror_pipeline_script: Path = Path("scripts/run_worldmirror_3dgs.sh")
    worker_gpu_id: int = Field(default=3, ge=0)
    worldmirror_python: Path = Path("/data/3dgs/conda_envs/hyworld2/bin/python")
    worldmirror_repo: Path = Path("/data/3dgs/projects/3dgs-deps/HY-World-2.0")
    worldmirror_model_root: Path = Path("/data1/3dgs/models/HY-World-2.0")
    scene_gpus: str = "0,1,2,3,4,5,6,7"
    scene_gpu_lock_file: Path = Path("/data1/3dgs/3dgs_app/locks/scene-accuracy.lock")
    scene_cache_root: Path = Path("/data1/3dgs/.cache/scene-hybrid")
    worker_gpu_pool: str = "0"
    splat_transform_bin: str = "splat-transform"
    splat_transform_node_bin: Path | None = None
    splat_transform_gpu: str = "cpu"
    splat_transform_dri_prime: str | None = None
    require_sog: bool = True
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"

    external_integration_enabled: bool = False
    external_api_token: SecretStr = SecretStr("")
    mq_bridge_api_token: SecretStr = SecretStr("")
    mq_ticket_oss_origins: str = "https://pipeaas.oss-cn-hangzhou.aliyuncs.com"
    platform_api_base_url: str = "https://platform.example.invalid/api"
    external_http_timeout_seconds: int = Field(default=120, ge=10, le=3600)
    external_callback_attempts: int = Field(default=6, ge=1, le=12)
    external_download_attempts: int = Field(default=6, ge=1, le=12)
    external_download_workers: int = Field(default=4, ge=1, le=8)
    external_download_range_bytes: int = Field(default=8 * 1024 * 1024, ge=65536, le=67108864)
    external_download_deadline_seconds: int = Field(default=7200, ge=60, le=86400)
    source_reuse_enabled: bool = False
    runtime_resource_limits_enabled: bool = False
    runtime_download_slots: int = Field(default=2, ge=1, le=6)
    runtime_sfm_slots: int = Field(default=6, ge=1, le=6)
    runtime_sfm_threads: int | Literal["auto"] = "auto"
    external_upload_attempts: int = Field(default=6, ge=1, le=12)
    external_upload_timeout_seconds: int = Field(default=300, ge=10, le=3600)

    @field_validator("runtime_sfm_threads")
    @classmethod
    def validate_sfm_threads(cls, value):
        if value != "auto" and not 1 <= value <= 32:
            raise ValueError("SfM thread policy must be auto or a legacy ceiling between 1 and 32")
        return value

    @field_validator("public_base_url", "tus_public_url", "platform_api_base_url")
    @classmethod
    def strip_trailing_url_space(cls, value: str) -> str:
        return value.strip()

    @field_validator("scene_gpus")
    @classmethod
    def validate_scene_gpus(cls, value: str) -> str:
        values = [item.strip() for item in value.split(",") if item.strip()]
        if not values:
            raise ValueError("GSPLAT_SCENE_GPUS must contain at least one GPU index")
        if any(not item.isdigit() or not 0 <= int(item) <= 7 for item in values):
            raise ValueError("GSPLAT_SCENE_GPUS entries must be integers from 0 through 7")
        if len(values) != len(set(values)):
            raise ValueError("GSPLAT_SCENE_GPUS entries must be unique")
        return ",".join(values)

    @field_validator("worker_gpu_pool")
    @classmethod
    def validate_worker_gpu_pool(cls, value: str) -> str:
        values = [item.strip() for item in value.split(",") if item.strip()]
        if len(values) != 1:
            raise ValueError(
                "GSPLAT_WORKER_GPU_POOL must contain one serial queue worker GPU"
            )
        if any(not item.isdigit() or not 0 <= int(item) <= 7 for item in values):
            raise ValueError("GSPLAT_WORKER_GPU_POOL entries must be integers from 0 through 7")
        return ",".join(values)

    @property
    def upload_dir(self) -> Path:
        return self.data_root / "uploads"

    @property
    def jobs_dir(self) -> Path:
        return self.data_root / "jobs"

    @property
    def allowed_extensions(self) -> set[str]:
        return {
            item.strip().lower() if item.strip().startswith(".") else f".{item.strip().lower()}"
            for item in self.allowed_video_extensions.split(",")
            if item.strip()
        }

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def ensure_directories(self) -> None:
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    def validate_runtime(self) -> None:
        if self.environment != "production":
            return
        if self.jwt_secret == "development-only-change-me":
            raise RuntimeError("GSPLAT_JWT_SECRET must be changed in production")
        if self.admin_password == "change-me":
            raise RuntimeError("GSPLAT_ADMIN_PASSWORD must be changed in production")
        if self.hook_secret == "development-hook-change-me":
            raise RuntimeError("GSPLAT_HOOK_SECRET must be changed in production")
        if self.external_integration_enabled:
            if len(self.external_api_token.get_secret_value()) < 32:
                raise RuntimeError(
                    "GSPLAT_EXTERNAL_API_TOKEN must contain at least 32 characters"
                )
            if not self.platform_api_base_url.startswith("https://"):
                raise RuntimeError("GSPLAT_PLATFORM_API_BASE_URL must use HTTPS")
        data_volumes = (Path("/data"), Path("/data1"))
        valid_data_root = self.data_root.is_absolute() and any(
            self.data_root.resolve().is_relative_to(volume) for volume in data_volumes
        )
        if not valid_data_root:
            raise RuntimeError(
                "Production GSPLAT_DATA_ROOT must be an absolute path below /data or /data1"
            )
        valid_scene_lock = self.scene_gpu_lock_file.is_absolute() and any(
            self.scene_gpu_lock_file.resolve().is_relative_to(volume)
            for volume in data_volumes
        )
        if not valid_scene_lock:
            raise RuntimeError(
                "Production GSPLAT_SCENE_GPU_LOCK_FILE must be an absolute path "
                "below /data or /data1"
            )
        if not self.scene_cache_root.is_absolute() or not any(
            self.scene_cache_root.resolve().is_relative_to(volume) for volume in data_volumes
        ):
            raise RuntimeError(
                "Production GSPLAT_SCENE_CACHE_ROOT must be an absolute path below /data or /data1"
            )
        scene_gpus = set(self.scene_gpus.split(","))
        worker_gpus = set(self.worker_gpu_pool.split(","))
        if not worker_gpus <= scene_gpus:
            raise RuntimeError(
                "The serial queue worker GPU must belong to GSPLAT_SCENE_GPUS"
            )
        if self.splat_transform_node_bin is not None:
            if not self.splat_transform_node_bin.is_absolute():
                raise RuntimeError("GSPLAT_SPLAT_TRANSFORM_NODE_BIN must be an absolute path")
            if not self.splat_transform_node_bin.is_file():
                raise RuntimeError("Configured splat-transform Node executable is unavailable")
        elif shutil.which("node") is None:
            raise RuntimeError(
                "Node is unavailable; configure GSPLAT_SPLAT_TRANSFORM_NODE_BIN"
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.validate_runtime()
    return settings
