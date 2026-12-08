from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError

from .config import Settings

bearer_scheme = HTTPBearer(auto_error=False)


def issue_access_token(settings: Settings, subject: str) -> tuple[str, int]:
    ttl_seconds = settings.jwt_ttl_minutes * 60
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_seconds),
        "type": "access",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256"), ttl_seconds


def decode_access_token(settings: Settings, token: str) -> str:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except InvalidTokenError as exc:
        raise ValueError("invalid or expired access token") from exc
    if payload.get("type") != "access" or not isinstance(payload.get("sub"), str):
        raise ValueError("invalid access token claims")
    return payload["sub"]


def issue_artifact_ticket(settings: Settings, subject: str, artifact_id: str) -> tuple[str, int]:
    ttl_seconds = settings.artifact_ticket_ttl_minutes * 60
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "artifact_id": artifact_id,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_seconds),
        "type": "artifact",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256"), ttl_seconds


def decode_artifact_ticket(settings: Settings, token: str, artifact_id: str) -> str:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except InvalidTokenError as exc:
        raise ValueError("invalid or expired artifact ticket") from exc
    if (
        payload.get("type") != "artifact"
        or payload.get("artifact_id") != artifact_id
        or not isinstance(payload.get("sub"), str)
    ):
        raise ValueError("artifact ticket scope does not match")
    return payload["sub"]


def authenticate_credentials(settings: Settings, username: str, password: str) -> bool:
    return secrets.compare_digest(username, settings.admin_username) and secrets.compare_digest(
        password, settings.admin_password
    )


def authenticate_authorization_header(settings: Settings, value: str | None) -> str:
    if settings.auth_disabled:
        return settings.admin_username
    if not value:
        raise ValueError("missing Authorization header")
    scheme, separator, token = value.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token:
        raise ValueError("Authorization must use Bearer authentication")
    return decode_access_token(settings, token)


def get_settings_from_request(request: Request) -> Settings:
    return request.app.state.settings


def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> str:
    settings: Settings = request.app.state.settings
    if settings.auth_disabled:
        return settings.admin_username
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return decode_access_token(settings, credentials.credentials)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
