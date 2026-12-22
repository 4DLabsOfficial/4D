"""Bridge for the independently launched native wrappers."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/backend/src"))
from gsplat_service.phase_scheduling.lease import guarded_main, slot  # noqa: E402,F401
