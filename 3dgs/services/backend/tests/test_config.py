from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from gsplat_service.config import Settings


def _production_settings(**overrides) -> Settings:
    return Settings(
        environment="production",
        jwt_secret="test-production-jwt",
        admin_password="test-production-password",
        hook_secret="test-production-hook",
        splat_transform_node_bin=Path(sys.executable),
        **overrides,
    )


@pytest.mark.parametrize("volume", ["/data", "/data1"])
def test_production_accepts_either_data_volume(volume: str) -> None:
    settings = _production_settings(
        data_root=f"{volume}/developer/3dgs_app",
        scene_gpu_lock_file=f"{volume}/developer/3dgs_app/locks/scene.lock",
        scene_cache_root=f"{volume}/developer/.cache/scene-hybrid",
    )
    settings.validate_runtime()


@pytest.mark.parametrize("field", ["data_root", "scene_gpu_lock_file", "scene_cache_root"])
@pytest.mark.parametrize("invalid", ["relative/path", "/home/developer/runtime", "/data1/../home/developer"])
def test_production_rejects_paths_outside_data_volumes(field: str, invalid: str) -> None:
    values = {"data_root": "/data1/3dgs/3dgs_app", field: invalid}
    with pytest.raises(RuntimeError, match="absolute path below /data or /data1"):
        _production_settings(**values).validate_runtime()


def test_scene_gpus_accepts_an_available_gpu_subset() -> None:
    settings = Settings(scene_gpus="0, 1,2,3")

    assert settings.scene_gpus == "0,1,2,3"


@pytest.mark.parametrize("scene_gpus", ["", "0,0", "0,8", "gpu0"])
def test_scene_gpus_rejects_empty_duplicate_or_invalid_values(scene_gpus: str) -> None:
    with pytest.raises(ValidationError):
        Settings(scene_gpus=scene_gpus)
