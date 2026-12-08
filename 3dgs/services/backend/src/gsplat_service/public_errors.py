"""Outward reconstruction errors; diagnostic text is never an output value."""

from __future__ import annotations

import json
from importlib.resources import files

CATALOG = json.loads(files(__package__).joinpath("public_errors.json").read_text(encoding="utf-8"))

ALIASES = {
    "EXPERIMENT_WORKER_INTERRUPTED": "WORKER_INTERRUPTED",
    "OOOSPLAT_WORKER_INTERRUPTED": "WORKER_INTERRUPTED",
    "API_RESTARTED": "WORKER_INTERRUPTED",
    "NATIVE_ENGINE_CRASH": "RECAPTURE_FAILED",
    "EXPORT_REPAIR_FAILED": "EXPORT_FAILED",
}
TRANSITION_FAILURE = {
    "source_download": "INPUT_DOWNLOAD_FAILED",
    "extracting_frames": "INPUT_PREPARATION_FAILED",
    "colmap": "SFM_FAILED",
    "training": "TRAINING_FAILED",
    "exporting": "EXPORT_FAILED",
}


def reconstruction_error(code=None, detail=None, stage=None) -> dict:
    key = code.upper() if isinstance(code, str) else ""
    key = ALIASES.get(key, key)
    if key not in CATALOG or key == "RECONSTRUCTION_FAILED":
        # Read legacy diagnostics for classification only; never render them.
        description = str(detail or "").casefold()
        if any(hint in description for hint in (
            "no valid learned-feature 3d tracks", "no actual main-map seed",
            "no finite sp/lightglue continuation", "final ordinary map has invalid geometry",
        )):
            key = "SFM_FAILED"
        else:
            key = TRANSITION_FAILURE.get(stage, "RECONSTRUCTION_FAILED")
    return {"code": key, **CATALOG[key]}


def for_job(job):
    if job.status != "failed":
        return None
    code, detail = job.error_code, job.error_message
    external = job.external_job
    # Legacy workers stored pipeline_failed on the native row even when the
    # callback had a more specific, structured download/publication code.
    if external is not None and (code or "").casefold() in {"", "pipeline_failed", "stage4_phase_failed"}:
        try:
            payload = json.loads(external.output_json or "{}")
            if isinstance(payload, dict) and payload.get("status") == "failed":
                outgoing = payload.get("error")
                if isinstance(outgoing, dict):
                    code = outgoing.get("code") or code
                    detail = detail or outgoing.get("message")
        except (ValueError, TypeError):
            pass
    return reconstruction_error(code, detail)
