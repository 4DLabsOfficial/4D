"""Stdlib bridge for native phase measurement in the supervised job ledger."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/backend/src"))
from gsplat_service.runtime_phases import PhaseRecorder, measure  # noqa: E402,F401
