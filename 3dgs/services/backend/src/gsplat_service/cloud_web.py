"""Fixed-platform, same-origin relay for the cloud browser frontend.

Platform API messages, authenticated model reads and bounded browser upload
parts pass through here. No stored platform account, service token or SDK token.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

PLATFORM_RESOURCES = frozenset(
    {"auth", "projects", "tasks", "datasets", "files", "processing-jobs"}
)
MAX_REQUEST_BYTES = 1024 * 1024
REQUEST_HEADERS = {"authorization", "accept", "content-type", "if-none-match"}
RESPONSE_HEADERS = {"content-type", "etag", "retry-after"}
STORAGE_HOST = "neux-embodied-ai-omni-data.obs.cn-north-4.myhuaweicloud.com"
MAX_UPLOAD_PART_BYTES = 8 * 1024 * 1024


def platform_bearer(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    if not re.fullmatch(r"Bearer \S+", authorization, re.IGNORECASE) or len(authorization) > 16_384:
        raise HTTPException(status_code=401, detail="platform login required")
    return authorization


def storage_upload_headers(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("invalid storage headers")
    headers: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise ValueError("invalid storage headers")
        lower = key.lower()
        if lower not in {"content-type", "content-md5"} and not lower.startswith(
            ("x-amz-", "x-obs-")
        ):
            raise ValueError("unsupported storage header")
        if len(item) > 8192 or "\r" in item or "\n" in item:
            raise ValueError("invalid storage header value")
        headers[key] = item
    return headers


def storage_url(value: object) -> httpx.URL:
    """Accept only the production bucket, never client-supplied arbitrary URLs."""
    if not isinstance(value, str):
        raise ValueError("missing file address")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.hostname != STORAGE_HOST
        or parsed.port not in {None, 443}
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise ValueError("unsupported platform storage address")
    return httpx.URL(value)


def cloud_web_router(platform_base_url: str) -> APIRouter:
    base = urlsplit(platform_base_url.rstrip("/"))
    if (
        base.scheme != "https"
        or not base.netloc
        or base.username
        or base.password
        or base.query
        or base.fragment
        or base.path not in {"", "/api"}
    ):
        raise ValueError("cloud web requires a fixed HTTPS platform API origin")
    origin = f"{base.scheme}://{base.netloc}"
    router = APIRouter()

    @router.put(
        "/app/platform-api/api/files/{file_id}/parts/{part_number}", include_in_schema=False
    )
    async def upload_part(file_id: int, part_number: int, request: Request) -> Response:
        if file_id <= 0 or file_id > 9_007_199_254_740_991 or not 1 <= part_number <= 10_000:
            raise HTTPException(status_code=400, detail="invalid file or part ID")
        authorization = platform_bearer(request)
        query = request.query_params
        upload_id = query.get("upload_id", "")
        if (
            len(query.multi_items()) != 1
            or not upload_id
            or len(upload_id) > 4096
            or any(character.isspace() for character in upload_id)
        ):
            raise HTTPException(status_code=400, detail="invalid upload ID")
        length = request.headers.get("content-length", "")
        if length and (not length.isdigit() or not 0 < int(length) <= MAX_UPLOAD_PART_BYTES):
            raise HTTPException(status_code=413, detail="upload part exceeds 8 MiB")
        # At most one 5 MiB App part is buffered, never an entire ZIP/video.
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_UPLOAD_PART_BYTES:
                raise HTTPException(status_code=413, detail="upload part exceeds 8 MiB")
            chunks.append(chunk)
        if not size or (length and size != int(length)):
            raise HTTPException(status_code=400, detail="invalid upload part length")
        async with httpx.AsyncClient(
            follow_redirects=False, trust_env=False, timeout=httpx.Timeout(180, connect=10)
        ) as client:
            try:
                # Platform authorization checks ownership of file + multipart ID.
                # No client-supplied target URL or stored service credentials.
                ticket = await client.send(
                    client.build_request(
                        "POST",
                        f"{origin}/api/files/multipart-part-url",
                        headers={
                            "Authorization": authorization,
                            "Content-Type": "application/json",
                        },
                        json={
                            "file_id": file_id,
                            "upload_id": upload_id,
                            "part_number": part_number,
                        },
                    ),
                    stream=True,
                )
                try:
                    if ticket.status_code not in {200, 201}:
                        raise HTTPException(
                            status_code=ticket.status_code
                            if ticket.status_code in {400, 401, 403, 404, 409}
                            else 502,
                            detail="platform upload access failed",
                        )
                    ticket_chunks: list[bytes] = []
                    ticket_size = 0
                    async for chunk in ticket.aiter_bytes():
                        ticket_size += len(chunk)
                        if ticket_size > MAX_REQUEST_BYTES:
                            raise ValueError("invalid platform upload response")
                        ticket_chunks.append(chunk)
                    body = json.loads(b"".join(ticket_chunks))
                    descriptor = body.get("data", body)
                    if int(descriptor.get("part_number", 0)) != part_number:
                        raise ValueError("incorrect upload part")
                    target = storage_url(descriptor.get("upload_url"))
                    headers = storage_upload_headers(descriptor.get("headers"))
                finally:
                    await ticket.aclose()
                # Intentionally omit the platform Bearer/cookies/Origin at OBS.
                upstream = await client.send(
                    client.build_request("PUT", target, headers=headers, content=b"".join(chunks)),
                    stream=True,
                )
                try:
                    if upstream.status_code not in {200, 201}:
                        raise HTTPException(status_code=502, detail="cloud storage upload failed")
                    etag = upstream.headers.get("etag", "")
                    if not etag or len(etag) > 1024 or "\r" in etag or "\n" in etag:
                        raise HTTPException(
                            status_code=502, detail="cloud upload response missing ETag"
                        )
                    return Response(
                        status_code=200,
                        headers={
                            "ETag": etag,
                            "Cache-Control": "private, no-store",
                            "X-Content-Type-Options": "nosniff",
                        },
                    )
                finally:
                    await upstream.aclose()
            except (ValueError, AttributeError, TypeError) as exc:
                raise HTTPException(
                    status_code=502, detail="invalid platform upload response"
                ) from exc
            except httpx.HTTPError as exc:
                raise HTTPException(status_code=502, detail="cloud upload interrupted") from exc

    @router.get("/app/platform-api/api/files/{file_id}/content", include_in_schema=False)
    async def model_content(file_id: int, request: Request) -> StreamingResponse:
        if file_id <= 0 or file_id > 9_007_199_254_740_991:
            raise HTTPException(status_code=400, detail="invalid file ID")
        authorization = request.headers.get("authorization", "")
        if (
            not re.fullmatch(r"Bearer \S+", authorization, re.IGNORECASE)
            or len(authorization) > 16_384
        ):
            raise HTTPException(status_code=401, detail="platform login required")
        client = httpx.AsyncClient(
            follow_redirects=False, trust_env=False, timeout=httpx.Timeout(120, connect=10)
        )
        upstream = None
        try:
            # The platform enforces the user's ownership before issuing a ticket.
            ticket = await client.send(
                client.build_request(
                    "GET",
                    f"{origin}/api/files/{file_id}/download",
                    headers={
                        "Authorization": authorization,
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                ),
                stream=True,
            )
            try:
                if ticket.status_code != 200:
                    raise HTTPException(
                        status_code=ticket.status_code
                        if ticket.status_code in {401, 403, 404}
                        else 502,
                        detail="platform file access failed",
                    )
                chunks: list[bytes] = []
                size = 0
                async for chunk in ticket.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_REQUEST_BYTES:
                        raise HTTPException(
                            status_code=502, detail="invalid platform file response"
                        )
                    chunks.append(chunk)
                body = json.loads(b"".join(chunks))
                descriptor = body.get("data", body)
                target = storage_url(descriptor.get("url"))
            finally:
                await ticket.aclose()
            # No platform credentials, cookies or user headers are sent to OBS.
            upstream = await client.send(
                client.build_request("GET", target, headers={"Accept-Encoding": "identity"}),
                stream=True,
            )
            if upstream.status_code != 200 or upstream.headers.get("content-encoding") not in {
                None,
                "identity",
            }:
                raise HTTPException(
                    status_code=404 if upstream.status_code == 404 else 502,
                    detail="cloud model read failed",
                )
        except (ValueError, AttributeError, TypeError) as exc:
            if upstream is not None:
                await upstream.aclose()
            await client.aclose()
            raise HTTPException(
                status_code=502, detail="unsupported platform storage address"
            ) from exc
        except httpx.HTTPError as exc:
            if upstream is not None:
                await upstream.aclose()
            await client.aclose()
            raise HTTPException(status_code=502, detail="cloud model download interrupted") from exc
        except BaseException:
            if upstream is not None:
                await upstream.aclose()
            await client.aclose()
            raise

        async def close() -> None:
            await upstream.aclose()
            await client.aclose()

        async def body_stream():
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await close()

        headers = {
            "Content-Type": "application/octet-stream",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        }
        if "content-length" in upstream.headers:
            headers["Content-Length"] = upstream.headers["content-length"]
        return StreamingResponse(body_stream(), headers=headers, background=BackgroundTask(close))

    @router.api_route(
        "/app/platform-api/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    async def relay(path: str, request: Request) -> StreamingResponse:
        segments = path.split("/")
        if re.fullmatch(r"api/files/[^/]+/(content|parts/[^/]+)", path):
            raise HTTPException(status_code=405, detail="method not allowed")
        if (
            len(segments) < 2
            or segments[0] != "api"
            or segments[1] not in PLATFORM_RESOURCES
            or any(part in {".", ".."} for part in segments)
            or "\\" in path
            or "%" in path
        ):
            raise HTTPException(status_code=404, detail="platform route not found")
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_REQUEST_BYTES:
                raise HTTPException(
                    status_code=413, detail="upload file bytes directly to object storage"
                )
            chunks.append(chunk)
        target = httpx.URL(f"{origin}/{path}").copy_with(query=request.scope["query_string"])
        client = httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(120, connect=10),
        )
        try:
            upstream = await client.send(
                client.build_request(
                    request.method,
                    target,
                    headers={
                        key: value
                        for key, value in request.headers.items()
                        if key in REQUEST_HEADERS
                    },
                    content=b"".join(chunks),
                ),
                stream=True,
            )
        except httpx.HTTPError as exc:
            await client.aclose()
            raise HTTPException(
                status_code=502, detail="cloud platform is temporarily unavailable"
            ) from exc
        except BaseException:
            await client.aclose()
            raise
        if upstream.is_redirect:
            await upstream.aclose()
            await client.aclose()
            raise HTTPException(status_code=502, detail="unexpected platform redirect")

        async def close() -> None:
            await upstream.aclose()
            await client.aclose()

        async def body():
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await close()

        return StreamingResponse(
            body(),
            status_code=upstream.status_code,
            headers={
                **{
                    key: value for key, value in upstream.headers.items() if key in RESPONSE_HEADERS
                },
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
            background=BackgroundTask(close),
        )

    return router
