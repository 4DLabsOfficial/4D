"""Isolated RocketMQ ingress and result outbox over a loopback reconstruction API."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import time
from concurrent.futures import Future
from contextlib import asynccontextmanager, closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request

from .external_protocol import OUTPUT_SPECS
from .schemas import ExternalInput, ExternalJobRequest

LOG = logging.getLogger(__name__)
JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
EXTERNAL_ID = re.compile(r"[A-Za-z0-9_.:-]{1,255}\Z")
MAX_BODY = 256 * 1024
CANCEL_RACE_WINDOW_SECONDS = 120


class InvalidMessage(ValueError):
    pass


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def origin(value: str) -> str:
    url = urlsplit(value)
    if url.username is not None or url.password is not None or url.fragment:
        raise InvalidMessage("Invalid endpoint URL")
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname == "127.0.0.1"):
        raise InvalidMessage("Expected HTTPS or an IPv4 loopback URL")
    if not url.hostname:
        raise InvalidMessage("Missing endpoint host")
    return f"{url.scheme}://{url.netloc.lower()}"


@dataclass(frozen=True)
class BridgeConfig:
    database: Path
    backend: str
    backend_token: str = field(repr=False)
    callback_port: int
    callback_key: str = field(repr=False)
    input_origins: frozenset[str]
    upload_origins: frozenset[str]

    def __post_init__(self):
        backend = urlsplit(self.backend)
        if (
            origin(self.backend) != self.backend
            or backend.scheme != "http"
            or backend.hostname != "127.0.0.1"
            or not backend.port
            or backend.port == self.callback_port
            or not 1 <= self.callback_port <= 65535
            or len(self.callback_key) < 32
            or not self.backend_token
        ):
            raise ValueError("Configure separate authenticated loopback endpoints")
        for allowed in (self.input_origins, self.upload_origins):
            if not allowed or any(origin(value) != value for value in allowed):
                raise ValueError("Configure explicit input and upload origins")

    @classmethod
    def from_env(cls):
        return cls(
            Path(os.environ["GSPLAT_MQ_DB"]),
            os.environ["GSPLAT_MQ_BACKEND"],
            os.environ["GSPLAT_MQ_BACKEND_TOKEN"],
            int(os.environ["GSPLAT_MQ_CALLBACK_PORT"]),
            os.environ["GSPLAT_MQ_CALLBACK_KEY"],
            frozenset(os.environ["GSPLAT_MQ_INPUT_ORIGINS"].split()),
            frozenset(os.environ["GSPLAT_MQ_UPLOAD_ORIGINS"].split()),
        )

    def callback_token(self, key):
        return hmac.new(self.callback_key.encode(), key.encode(), hashlib.sha256).hexdigest()


def parse_job(config, key, body):
    if not isinstance(key, str) or not JOB_ID.fullmatch(key) or len(body) > MAX_BODY:
        raise InvalidMessage("Invalid message key or size")
    raw = json.loads(body)
    if (
        not isinstance(raw, dict)
        or raw.get("job_id") != key
        or raw.get("result_transport") != "rocketmq"
        or "callback" in raw
        or raw.get("recapture") is not None
        or type(raw.get("dataset_id")) is not int
        or not 1 <= raw["dataset_id"] <= 2147483647
    ):
        raise InvalidMessage("Invalid RocketMQ task envelope")
    raw["callback"] = {
        "url": f"http://127.0.0.1:{config.callback_port}/result/{key}",
        "method": "POST",
        "headers": {"Authorization": "Bearer " + config.callback_token(key)},
    }
    raw_input = raw.get("input")
    if isinstance(raw_input, dict) and raw_input.get("type") == "job_download_ticket":
        if "expires_at" in raw:
            raise InvalidMessage("Source-ticket tasks cannot include a direct-link expiry")
    request = ExternalJobRequest.model_validate(raw)
    if len(request.input.files) != 1 or request.upload.method != "POST":
        raise InvalidMessage("Invalid job endpoints")
    if origin(request.upload.url) not in config.upload_origins:
        raise InvalidMessage("Unapproved endpoint origin")
    endpoints = [request.upload.headers]
    if isinstance(request.input, ExternalInput):
        source = request.input.files[0]
        if source.method != "GET" or origin(source.url) not in config.input_origins:
            raise InvalidMessage("Unapproved endpoint origin")
        endpoints.append(source.headers)
    for headers in endpoints:
        if any(
            name.lower() in ("host", "proxy-authorization", "transfer-encoding", "connection")
            for name in headers
        ):
            raise InvalidMessage("Forbidden endpoint header")
    stable = request.model_dump(mode="json", exclude={"expires_at", "callback", "upload"})
    if isinstance(request.input, ExternalInput):
        for item in stable["input"]["files"]:
            del item["url"], item["headers"]
    else:
        del stable["input"]["token"]
    stable["upload_path"] = urlsplit(request.upload.url).path
    stable["upload_origin"] = origin(request.upload.url)
    return request, hashlib.sha256(compact(stable).encode()).hexdigest()


def terminal_payload(value):
    job_id, dataset_id, external_id = value["job_id"], value["dataset_id"], value["external_job_id"]
    status = value["status"]
    if (
        not isinstance(job_id, str)
        or not JOB_ID.fullmatch(job_id)
        or type(dataset_id) is not int
        or dataset_id <= 0
        or not isinstance(external_id, str)
        or not EXTERNAL_ID.fullmatch(external_id)
        or status not in ("success", "failed")
    ):
        raise InvalidMessage("Invalid result identity or status")
    result = {
        "job_id": job_id,
        "dataset_id": dataset_id,
        "external_job_id": external_id,
        "status": status,
    }
    if status == "success":
        outputs = value["outputs"]
        if (
            not isinstance(outputs, list)
            or len(outputs) != len(OUTPUT_SPECS)
            or {item["role"] for item in outputs} != set(OUTPUT_SPECS)
        ):
            raise InvalidMessage("Expected all output roles")
        result["outputs"] = []
        for item in sorted(outputs, key=lambda output: output["role"]):
            role, path, object_key = item["role"], item["relative_path"], item["object_key"]
            length, md5 = item["file_size"], item["content_md5"]
            if (
                path != OUTPUT_SPECS[role][0]
                or not isinstance(object_key, str)
                or not 1 <= len(object_key) <= 512
                or object_key.startswith("/")
                or any(part in ("", ".", "..") for part in object_key.split("/"))
                or any(character in object_key for character in ("#", "?", ":", "\\"))
                or type(length) is not int
                or length <= 0
                or not isinstance(md5, str)
                or not re.fullmatch(r"[a-f0-9]{32}", md5)
            ):
                raise InvalidMessage("Invalid published output")
            result["outputs"].append(
                {
                    "role": role,
                    "relative_path": path,
                    "object_key": object_key,
                    "file_size": length,
                    "content_md5": md5,
                }
            )
    else:
        code = (value.get("error") or {}).get("code", "RECONSTRUCTION_FAILED")
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9_]{1,120}", code):
            code = "RECONSTRUCTION_FAILED"
        result["error"] = {"code": code, "message": "Reconstruction could not be completed."}
    metrics = value.get("metrics")
    if isinstance(metrics, dict):
        result["metrics"] = {
            name: metrics[name]
            for name in ("duration_sec", "input_frame_count", "gaussian_count")
            if type(metrics.get(name)) in (int, float) and 0 <= metrics[name] < 1e12
        }
    return result


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if path.parent.stat().st_mode & 0o077 or path.is_symlink():
            raise ValueError("Use a private outbox directory")
        self.path = path
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        if path.stat().st_mode & 0o077:
            raise ValueError("Use a private outbox database")
        with self.open() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, dataset INTEGER NOT NULL, digest TEXT NOT NULL,
                request TEXT, external_id TEXT, result TEXT, sent INTEGER NOT NULL DEFAULT 0,
                retry_at REAL NOT NULL DEFAULT 0, retry_result_at REAL NOT NULL DEFAULT 0
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS cancellations (
                id TEXT PRIMARY KEY, received_at REAL NOT NULL,
                applied INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0
            )""")

    @contextmanager
    def open(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    def accept(self, request, digest):
        with self.open(write=True) as db:
            if self.is_cancelled(request.job_id, db=db):
                return
            row = db.execute("SELECT digest FROM jobs WHERE id=?", (request.job_id,)).fetchone()
            if row is not None:
                if row["digest"] != digest:
                    raise InvalidMessage("Conflicting duplicate job")
                return
            db.execute(
                "INSERT INTO jobs(id,dataset,digest,request) VALUES(?,?,?,?)",
                (request.job_id, request.dataset_id, digest, request.model_dump_json()),
            )

    def pending(self, *, result=False):
        query = (
            "result IS NOT NULL AND sent=0 AND retry_result_at<=?"
            if result
            else "request IS NOT NULL AND result IS NULL AND retry_at<=?"
        )
        with self.open() as db:
            return db.execute(
                f"SELECT * FROM jobs WHERE {query} AND NOT EXISTS "
                "(SELECT 1 FROM cancellations WHERE cancellations.id=jobs.id) ORDER BY rowid LIMIT 1",
                (time.time(),),
            ).fetchone()

    def is_cancelled(self, key, *, db=None):
        if db is None:
            with self.open() as opened:
                return self.is_cancelled(key, db=opened)
        return db.execute("SELECT 1 FROM cancellations WHERE id=?", (key,)).fetchone() is not None

    def cancel(self, key):
        with self.open(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO cancellations(id,received_at) VALUES(?,?)", (key, time.time())
            )
            db.execute("UPDATE jobs SET request=NULL WHERE id=?", (key,))

    def pending_cancel(self):
        with self.open() as db:
            return db.execute(
                "SELECT cancellations.*, jobs.id IS NOT NULL AS has_receipt "
                "FROM cancellations LEFT JOIN jobs ON cancellations.id=jobs.id "
                "WHERE applied=0 AND cancellations.retry_at<=? ORDER BY cancellations.rowid LIMIT 1",
                (time.time(),),
            ).fetchone()

    def finish_cancel(self, key, *, retry=False):
        with self.open(write=True) as db:
            db.execute(
                "UPDATE cancellations SET applied=?,retry_at=? WHERE id=?",
                (int(not retry), time.time() + 3 if retry else 0, key),
            )

    def defer(self, key, *, result=False):
        column = "retry_result_at" if result else "retry_at"
        with self.open(write=True) as db:
            db.execute(f"UPDATE jobs SET {column}=? WHERE id=?", (time.time() + 5, key))

    def dispatched(self, key, external_id):
        with self.open(write=True) as db:
            db.execute(
                "UPDATE jobs SET external_id=?,request=NULL WHERE id=? AND result IS NULL",
                (external_id, key),
            )

    def record(self, value):
        result = terminal_payload(value)
        key, dataset, external_id = (
            result[name] for name in ("job_id", "dataset_id", "external_job_id")
        )
        payload = compact(result)
        with self.open(write=True) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            if (
                row is None
                or row["dataset"] != dataset
                or row["external_id"] not in (None, external_id)
            ):
                raise InvalidMessage("Result does not match an admitted task")
            if self.is_cancelled(key, db=db):
                return
            if row["result"] is not None:
                prior = json.loads(row["result"])
                if {k: v for k, v in prior.items() if k != "metrics"} != {
                    k: v for k, v in result.items() if k != "metrics"
                }:
                    raise InvalidMessage("Conflicting result already recorded")
                return
            db.execute(
                "UPDATE jobs SET result=?,external_id=?,request=NULL WHERE id=?",
                (payload, external_id, key),
            )

    def sent(self, key, payload):
        with self.open(write=True) as db:
            db.execute("UPDATE jobs SET sent=1 WHERE id=? AND result=?", (key, payload))


class Bridge:
    def __init__(self, config, broker, *, transport=None):
        self.config, self.broker = config, broker
        self.store = Store(config.database)
        self.transport = transport

    def consume(self):
        message = self.broker.receive()
        if message is None:
            return
        try:
            keys = message.keys
            if isinstance(keys, (set, frozenset, list, tuple)):
                keys = next(iter(keys)) if len(keys) == 1 else None
            request = self.accept_task(keys, message.body)
        except (ValueError, KeyError, TypeError):
            LOG.warning("Rejected malformed or conflicting MQ task; message was not acknowledged")
            return
        self.broker.ack(message)
        LOG.info("MQ task acknowledged: job=%s dataset=%s", request.job_id, request.dataset_id)

    def accept_task(self, key, body):
        request, digest = parse_job(self.config, key, body)
        self.store.accept(request, digest)
        return request

    def accept_cancel(self, key, body):
        if json.loads(body) != {"job_id": key}:
            raise InvalidMessage("Invalid MQ cancellation envelope")
        self.store.cancel(key)

    def process_cancel(self):
        row = self.store.pending_cancel()
        if row is None:
            return
        key = row["id"]
        try:
            with httpx.Client(transport=self.transport, trust_env=False, timeout=15) as client:
                response = client.post(
                    f"{self.config.backend}/v1/3dgs/mq-cancellations/{key}",
                    headers={"Authorization": "Bearer " + self.config.backend_token},
                )
                if response.status_code == 404 and response.json().get("detail") == "platform job not found":
                    # A dispatch already in flight may commit after this lookup. Keep the
                    # tombstone and retry during that window if an ingress receipt exists.
                    retry = row["has_receipt"] and time.time() - row["received_at"] < CANCEL_RACE_WINDOW_SECONDS
                    self.store.finish_cancel(key, retry=retry)
                    return
                response.raise_for_status()
                result = response.json()
                if result.get("job_id") != key or result.get("accepted") is not True:
                    raise InvalidMessage("Invalid cancellation receipt")
                self.store.finish_cancel(key)
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, OSError) as error:
            LOG.warning("MQ cancellation deferred: %s", type(error).__name__)
            self.store.finish_cancel(key, retry=True)

    def reject(self, key, dataset, code):
        self.store.record(
            {
                "job_id": key,
                "dataset_id": dataset,
                "external_job_id": "mq-" + hashlib.sha256(key.encode()).hexdigest(),
                "status": "failed",
                "error": {"code": code},
            }
        )

    def dispatch(self):
        row = self.store.pending()
        if row is None:
            return
        key = row["id"]
        transport = self.transport
        url = self.config.backend + "/v1/3dgs/jobs"
        headers = {"Authorization": "Bearer " + self.config.backend_token}
        try:
            with httpx.Client(transport=transport, trust_env=False, timeout=15) as client:
                # Recover a lost dispatch receipt even if the input grant has expired.
                prior = client.get(f"{url}/{key}", headers=headers)
                if prior.status_code != 404:
                    prior.raise_for_status()
                    receipt = prior.json()
                    if receipt.get("job_id") != key or receipt.get("dataset_id") != row["dataset"]:
                        raise InvalidMessage("Backend receipt does not match the job")
                else:
                    request = ExternalJobRequest.model_validate_json(row["request"])
                    expiry = request.expires_at
                    if expiry is not None and expiry.replace(
                        tzinfo=expiry.tzinfo or timezone.utc
                    ) <= datetime.now(timezone.utc):
                        self.reject(key, row["dataset"], "SOURCE_GRANT_EXPIRED")
                        return
                    if self.store.is_cancelled(key):
                        return
                    response = client.post(url, headers=headers, json=json.loads(row["request"]))
                    if response.status_code in (400, 413, 415, 422):
                        self.reject(key, row["dataset"], "INVALID_INPUT")
                        return
                    response.raise_for_status()
                    receipt = response.json()
                    if receipt.get("accepted") is False and not (receipt.get("error") or {}).get(
                        "retryable"
                    ):
                        self.reject(
                            key,
                            row["dataset"],
                            (receipt.get("error") or {}).get("code", "INVALID_INPUT"),
                        )
                        return
                external_id = receipt.get("external_job_id")
                if not isinstance(external_id, str) or not EXTERNAL_ID.fullmatch(external_id):
                    raise InvalidMessage("Missing backend job ID")
                if prior.status_code != 404 and receipt.get("status") in ("failed", "cancelled"):
                    self.store.record(
                        {
                            "job_id": key,
                            "dataset_id": row["dataset"],
                            "external_job_id": external_id,
                            "status": "failed",
                            "error": {"code": receipt.get("error_code") or "RECONSTRUCTION_FAILED"},
                        }
                    )
                    return
                self.store.dispatched(key, external_id)
                LOG.info("MQ task admitted by shared backend: job=%s native=%s", key, external_id)
        except (httpx.HTTPError, ValueError, TypeError, OSError) as error:
            LOG.warning("MQ dispatch deferred: %s", type(error).__name__)
            self.store.defer(key)

    def publish(self):
        row = self.store.pending(result=True)
        if row is None:
            return
        if self.store.is_cancelled(row["id"]):
            return
        try:
            self.broker.publish(row["id"], row["result"].encode())
        except Exception as error:
            LOG.warning("MQ result publication deferred: %s", type(error).__name__)
            self.store.defer(row["id"], result=True)
            return
        self.store.sent(row["id"], row["result"])
        LOG.info("MQ terminal result accepted by broker: job=%s", row["id"])


def route_through_public_proxy(client, public_endpoints):
    """Keep broker identity and queue IDs, but use the TLS proxy for their transport."""
    rpc = client.rpc_client
    query_route = rpc.query_topic_route_async

    def query(*args, **kwargs):
        source = query_route(*args, **kwargs)
        routed = Future()

        def completed(receipt):
            if not routed.set_running_or_notify_cancel():
                return
            try:
                original = receipt.result()
                response = type(original)()
                response.CopyFrom(original)
                for queue in response.message_queues:
                    queue.broker.endpoints.CopyFrom(public_endpoints)
            except Exception as error:
                routed.set_exception(error)
            else:
                routed.set_result(response)

        source.add_done_callback(completed)
        return routed

    rpc.query_topic_route_async = query


class Broker:
    def __init__(self):
        from rocketmq import (
            ClientConfiguration,
            Credentials,
            FilterExpression,
            Message,
            Producer,
            SimpleConsumer,
        )

        endpoint, task, result, group = (
            os.environ[f"GSPLAT_MQ_{name}"]
            for name in ("ENDPOINT", "TASK_TOPIC", "RESULT_TOPIC", "TASK_GROUP")
        )
        user, password = (os.environ[f"GSPLAT_MQ_{name}"] for name in ("USERNAME", "PASSWORD"))
        local = endpoint.startswith("127.0.0.1:")
        if (
            not re.fullmatch(r"[A-Za-z0-9.-]+:[0-9]+", endpoint)
            or task == result
            or not all(JOB_ID.fullmatch(value) for value in (task, result, group))
            or bool(user) != bool(password)
            or (not local and not user)
        ):
            raise ValueError("Invalid RocketMQ configuration")
        config = ClientConfiguration(endpoint, Credentials(user, password))
        self.consumer = SimpleConsumer(
            config, group, {task: FilterExpression()}, await_duration=3, tls_enable=not local
        )
        self.producer = Producer(config, (result,), tls_enable=not local)
        if os.environ.get("GSPLAT_MQ_ROUTE_VIA_PUBLIC_PROXY") == "1":
            if local:
                raise ValueError("Public proxy routing requires TLS")
            for client in (self.consumer, self.producer):
                route_through_public_proxy(client, config.rpc_endpoints.endpoints)
            LOG.info("MQ transport will use the configured public TLS proxy for broker routes")
        self.topic, self.message_class = result, Message

    def receive(self):
        if not self.consumer.is_running:
            self.consumer.startup()
        items = self.consumer.receive(1, 120)
        return items[0] if items else None

    def ack(self, message):
        self.consumer.ack(message)

    def publish(self, key, body):
        if not self.producer.is_running:
            self.producer.startup()
        message = self.message_class()
        message.topic, message.keys, message.body = self.topic, key, body
        self.producer.send(message)

    def close(self):
        for client in (self.consumer, self.producer):
            if client.is_running:
                client.shutdown()


class RemotingBroker:
    """Delegate wire protocol and broker acknowledgement to the local Java SDK."""

    def __init__(self, port, token, *, transport=None):
        if not 1 <= port <= 65535 or len(token) < 32:
            raise ValueError("Configure the authenticated Remoting adapter")
        self.endpoint = f"http://127.0.0.1:{port}"
        self.token = token
        self.transport = transport

    def receive(self):
        # The Java PushConsumers call the authenticated ingress endpoint.
        return None

    def publish(self, key, body):
        with httpx.Client(transport=self.transport, trust_env=False, timeout=12) as client:
            response = client.post(
                f"{self.endpoint}/results/{key}", content=body,
                headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
            )
            response.raise_for_status()
            if response.status_code != 204:
                raise InvalidMessage("Missing Remoting broker send confirmation")

    def close(self):
        pass


def make_app(bridge, *, background=True):
    @asynccontextmanager
    async def lifespan(_app):
        stop = asyncio.Event()

        async def cycle(operation):
            while not stop.is_set():
                try:
                    await asyncio.to_thread(operation)
                    pause = 0.15
                except Exception as error:
                    LOG.warning("MQ bridge operation deferred: %s", type(error).__name__)
                    pause = 5
                try:
                    await asyncio.wait_for(stop.wait(), pause)
                except asyncio.TimeoutError:
                    pass

        tasks = (
            [
                asyncio.create_task(cycle(op))
                for op in (bridge.consume, bridge.dispatch, bridge.publish, bridge.process_cancel)
            ]
            if background
            else []
        )
        try:
            yield
        finally:
            stop.set()
            if tasks:
                await asyncio.gather(*tasks)
                await asyncio.to_thread(bridge.broker.close)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    async def read_envelope(request):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_BODY:
                raise HTTPException(413, "MQ message is too large")
            data.extend(chunk)
        return data

    if isinstance(bridge.broker, RemotingBroker):
        @app.post("/_remoting/{kind}/{key}", status_code=204)
        async def remoting_ingress(kind: str, key: str, request: Request):
            handler = {"tasks": bridge.accept_task, "cancellations": bridge.accept_cancel}.get(kind)
            if handler is None:
                raise HTTPException(404, "Unknown Remoting message type")
            if not hmac.compare_digest(
                (request.headers.get("Authorization") or "").encode(),
                ("Bearer " + bridge.broker.token).encode(),
            ):
                raise HTTPException(401, "Invalid Remoting adapter authorization")
            if not JOB_ID.fullmatch(key):
                raise HTTPException(422, "Invalid MQ message key")
            data = await read_envelope(request)
            try:
                await asyncio.to_thread(handler, key, data)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                raise HTTPException(422, "Invalid or conflicting MQ message") from error

    @app.post("/result/{key}")
    async def result(key: str, request: Request):
        if not JOB_ID.fullmatch(key) or not hmac.compare_digest(
            (request.headers.get("Authorization") or "").encode(),
            ("Bearer " + bridge.config.callback_token(key)).encode(),
        ):
            raise HTTPException(401, "Invalid result authorization")
        data = await read_envelope(request)
        try:
            value = json.loads(data)
            if value["job_id"] != key:
                raise InvalidMessage("Job ID does not match")
            await asyncio.to_thread(bridge.store.record, value)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise HTTPException(409, "Result does not match the admitted task") from error
        return {"accepted": True, "job_id": key}

    return app


def main():
    import uvicorn

    os.umask(0o077)
    # The SDK uses the local clock when formatting its UTC request signature.
    os.environ["TZ"] = "UTC"
    time.tzset()
    config = BridgeConfig.from_env()
    mode = os.environ.get("GSPLAT_MQ_TRANSPORT", "grpc")
    agent = os.environ.get("GSPLAT_MQ_CLAIM_AGENT", "0")
    if agent not in ("0", "1") or (agent == "1" and mode != "remoting"):
        raise ValueError("The claim agent requires Remoting and an explicit 0/1 switch")
    if mode == "remoting":
        port = int(os.environ["GSPLAT_MQ_REMOTING_PORT"])
        if port in (urlsplit(config.backend).port, config.callback_port):
            raise ValueError("Use a separate loopback port for the Remoting adapter")
        broker = RemotingBroker(port, os.environ["GSPLAT_MQ_REMOTING_TOKEN"])
    elif mode == "grpc":
        broker = Broker()
    else:
        raise ValueError("Unsupported RocketMQ transport")
    if agent == "1":
        from .claim_agent import from_env

        bridge = from_env(config, broker)
    else:
        bridge = Bridge(config, broker)
    uvicorn.run(
        make_app(bridge),
        host="127.0.0.1",
        port=config.callback_port,
        access_log=False,
    )


if __name__ == "__main__":
    from .rocketmq_bridge import main as run

    run()
