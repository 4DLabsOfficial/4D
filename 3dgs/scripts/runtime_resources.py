"""Stdlib-only shared runtime resource admission for native engine adapters."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/backend/src"))
from gsplat_service.runtime_resources import environment_slot  # noqa: E402,F401
