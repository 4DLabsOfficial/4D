from __future__ import annotations

import json
import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from .auth import authenticate_authorization_header
from .database import get_session
from .models import Upload, utcnow

router = APIRouter(prefix="/internal/tus", tags=["internal"])


def _lookup(mapping: Any, *names: str) -> Any:
    if not isinstance(mapping, dict):
        return None
    lowered = {str(key).lower(): value for key, value in mapping.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


def _hook_parts(payload: dict) -> tuple[str, dict, dict, dict]:
    hook_type = str(_lookup(payload, "Type", "type") or "")
    event = _lookup(payload, "Event", "event") or {}
    upload = _lookup(event, "Upload", "upload") or {}
    request = _lookup(event, "HTTPRequest", "httpRequest") or {}
    metadata = _lookup(upload, "MetaData", "metadata") or {}
    return hook_type, upload, request, metadata


def _request_header(request: dict, name: str) -> str | None:
    headers = _lookup(request, "Header", "header") or {}
    value = _lookup(headers, name)
    if isinstance(value, list):
        return str(value[0]) if value else None
    return str(value) if value is not None else None


def _empty_response(**extra: Any) -> dict:
    # Omitting HTTPResponse preserves tusd's protocol response (201 for a
    # successful upload creation). A StatusCode of 200 here would override it.
    response: dict[str, Any] = {"RejectUpload": False}
    response.update(extra)
    return response


def _reject(status_code: int, message: str) -> dict:
    return {
        "HTTPResponse": {
            "StatusCode": status_code,
            "Header": {"Content-Type": "application/json"},
            "Body": json.dumps({"detail": message}, ensure_ascii=False),
        },
        "RejectUpload": True,
    }


@router.post("/hooks")
def handle_tus_hook(
    payload: dict,
    request: Request,
    secret: Annotated[str, Query()],
    session: Annotated[Session, Depends(get_session)],
) -> dict:
    settings = request.app.state.settings
    if not secrets.compare_digest(secret, settings.hook_secret):
        raise HTTPException(status_code=403, detail="invalid hook secret")

    hook_type, upload_info, http_request, metadata = _hook_parts(payload)
    upload_id = str(_lookup(metadata, "uploadId", "upload_id") or "")
    tus_id = str(_lookup(upload_info, "ID", "id") or "")

    if hook_type == "pre-create":
        authorization = _request_header(http_request, "Authorization")
        try:
            owner = authenticate_authorization_header(settings, authorization)
        except ValueError as exc:
            return _reject(401, str(exc))
        record = session.get(Upload, upload_id)
        if record is None or record.owner != owner:
            return _reject(404, "upload reservation not found")
        if record.status not in {"created", "uploading"}:
            return _reject(409, f"upload is already {record.status}")
        reported_size = int(_lookup(upload_info, "Size", "size") or -1)
        if reported_size != record.size_bytes:
            return _reject(409, "upload size does not match reservation")
        record.status = "uploading"
        record.tus_id = record.id
        session.commit()
        normalized_metadata = dict(metadata)
        normalized_metadata["uploadId"] = record.id
        normalized_metadata["filename"] = record.filename
        normalized_metadata["filetype"] = record.content_type
        return _empty_response(ChangeFileInfo={"ID": record.id, "MetaData": normalized_metadata})

    record_id = tus_id or upload_id
    record = session.get(Upload, record_id) if record_id else None
    if record is None:
        return _empty_response()

    offset = int(_lookup(upload_info, "Offset", "offset") or 0)
    bounded_offset = min(max(offset, 0), record.size_bytes)
    # Non-blocking tus hooks may arrive out of order. Never move persisted
    # progress or lifecycle state backwards when a delayed hook is delivered.
    record.received_bytes = max(record.received_bytes, bounded_offset)
    if hook_type in {"post-create", "post-receive"}:
        if record.status in {"created", "uploading"}:
            record.status = "uploading"
    elif hook_type == "post-finish":
        if record.status not in {"ready", "failed", "terminated"}:
            record.status = "uploaded"
            record.received_bytes = record.size_bytes
            record.storage_path = str(settings.upload_dir / record.id)
            record.completed_at = utcnow()
    elif hook_type == "post-terminate":
        # tusd has already removed the file when this hook is emitted. Treat
        # termination as authoritative even after validation, and ensure a
        # delayed post-finish hook cannot advertise the deleted file as ready.
        record.status = "terminated"
        record.storage_path = None
        record.error_message = "upload terminated by client"
        record.completed_at = utcnow()
    session.commit()
    return _empty_response()
