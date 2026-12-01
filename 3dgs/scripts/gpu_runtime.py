"""Stdlib-only GPU phase guard for the native engine interpreters."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/backend/src"))
from gsplat_service.gpu_runtime import enabled, gpu_sfm_slot, wait_for_gpu  # noqa: E402,F401
