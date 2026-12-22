"""Run the existing Python bridge and pinned Java Remoting adapter in one unit."""

from datetime import datetime
import hashlib
from http.client import HTTPException
import os
from pathlib import Path
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path("/data1/3dgs/mq")
SDK = Path("/data1/3dgs/rocketmq/lib")
SDK_DIGEST = "474add46228ef2bd742bcf104d758951c9465e9eb6945478b5152f0bec77c020"
HOST, PORT = "harbor.tokenfair.cn", 54876
ENDPOINT = f"{HOST}:{PORT}"
EXPECTED = {"TASK_TOPIC": "4DLABS_3DGS_TASKS", "TASK_GROUP": "4DLABS_3DGS_WORKERS",
            "RESULT_TOPIC": "4DLABS_3DGS_RESULTS", "CALLBACK_PORT": "18766"}
OPENER = build_opener(ProxyHandler({}))
STOPPED = False


def verify_sdk(directory):
    manifest = hashlib.sha256()
    for jar in sorted(directory.iterdir()):
        if jar.suffix.lower() != ".jar":
            continue
        if jar.is_symlink() or not jar.is_file():
            raise ValueError("Untrusted SDK entry")
        checksum = hashlib.sha256(jar.read_bytes()).hexdigest()
        manifest.update(f"{checksum}  {jar.name}\n".encode())
    if manifest.hexdigest() != SDK_DIGEST:
        raise ValueError("Unexpected Remoting SDK library set")


def request_stop(*_):
    global STOPPED
    STOPPED = True


def tls_pin():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with socket.create_connection((HOST, PORT), timeout=5) as connection:
        with context.wrap_socket(connection, server_hostname=HOST) as verified:
            leaf = verified.getpeercert(binary_form=True)
            print(f"Verified Remoting TLS hostname, protocol={verified.version()}, "
                  f"certificate_sha256={hashlib.sha256(leaf).hexdigest()}, "
                  f"expires={verified.getpeercert().get('notAfter')}", flush=True)
    # SDK 5.5.1 accepts a PEM file but doesn't consistently set an endpoint name
    # on its SSLEngine. Trust only the leaf from the verified hostname handshake.
    path = ROOT / "verified-peer.crt"
    temporary = path.with_name(f".verified-peer-{os.getpid()}.crt")
    with temporary.open("x") as handle:
        handle.write(ssl.DER_cert_to_PEM_cert(leaf))
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)
    return path


def http_code(port, path):
    try:
        with OPENER.open(Request(f"http://127.0.0.1:{port}{path}", data=b"", method="POST"), timeout=1) as result:
            return result.status
    except HTTPError as error:
        return error.code
    except (URLError, OSError, HTTPException):
        return 0


def wait_for_http(process, port, path):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and not STOPPED and process.poll() is None:
        if http_code(port, path) == 401:
            return
        time.sleep(0.3)
    raise RuntimeError("Local Remoting listener did not become ready")


def terminate(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(12)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(5)


def status(message):
    print(message, flush=True)
    address = os.getenv("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.settimeout(0.5)
                sock.sendto(("STATUS=" + message).encode(), address)
        except OSError:
            pass


def supervise(bridge, start_adapter):
    delay = 5
    while not STOPPED and bridge.poll() is None:
        adapter = None
        try:
            status("Connecting: checking Remoting TLS and signed topic routes")
            adapter = start_adapter()
            deadline = time.monotonic() + 75
            next_check = 0
            confirmed = False
            while not STOPPED and bridge.poll() is None:
                if adapter.poll() is not None:
                    raise RuntimeError("adapter exited")
                now = time.monotonic()
                if now >= next_check:
                    code = http_code(18767, "/health/ready")
                    if code == 204:
                        if not confirmed:
                            status("Ready: task membership, cancellation subscription and result route verified")
                        confirmed = True
                        deadline = now + 75
                        delay = 5
                    elif confirmed:
                        confirmed = False
                        status("Degraded: consumer readiness lost; allowing SDK reconnect")
                    elif now >= deadline:
                        raise TimeoutError("consumer readiness deadline exceeded")
                    next_check = now + (10 if confirmed else 3)
                time.sleep(0.5)
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
            status(f"Offline: Remoting {type(exc).__name__}; retry in {delay}s; callback bridge retained")
        finally:
            terminate(adapter)
        retry = time.monotonic() + delay
        while not STOPPED and bridge.poll() is None and time.monotonic() < retry:
            time.sleep(0.5)
        delay = min(60, delay * 2)
    return 0 if STOPPED else 1


def main():
    os.umask(0o077)
    from dotenv import dotenv_values
    from gsplat_service.rocketmq_bridge import BridgeConfig

    settings = dotenv_values("/data1/3dgs/config/mq.env", interpolate=False)
    if not settings or any(not key.startswith("GSPLAT_MQ_") or not value
                           for key, value in settings.items()):
        raise ValueError("Incomplete private Remoting settings")
    os.environ.update(settings)
    BridgeConfig.from_env()
    verify_sdk(SDK)
    if sys.argv[1:] not in ([], ["--preflight"]):
        raise ValueError("Unexpected Remoting arguments")
    for suffix, expected in EXPECTED.items():
        if os.environ.get("GSPLAT_MQ_" + suffix) != expected:
            raise ValueError("Incorrect Remoting setting: " + suffix)
    for suffix in ("USERNAME", "PASSWORD", "REMOTING_INSTANCE"):
        if not os.environ.get("GSPLAT_MQ_" + suffix):
            raise ValueError("Missing private setting: " + suffix)
    if os.environ.get("GSPLAT_MQ_DB") != str(ROOT / "outbox.sqlite"):
        raise ValueError("Unexpected outbox location")
    env = os.environ | {"GSPLAT_MQ_TRANSPORT": "remoting", "GSPLAT_MQ_REMOTING_ENDPOINT": ENDPOINT,
                        "GSPLAT_MQ_REMOTING_TLS": "true", "GSPLAT_MQ_REMOTING_PORT": "18767",
                        "GSPLAT_MQ_REMOTING_PRODUCER_GROUP": "4DLABS_3DGS_RESULTS_A100",
                        "GSPLAT_MQ_CANCEL_TOPIC": "4DLABS_3DGS_CANCEL",
                        "GSPLAT_MQ_CANCEL_GROUP": "4DLABS_3DGS_CANCEL_3DGS",
                        "GSPLAT_MQ_REMOTING_TOKEN": secrets.token_urlsafe(48)}
    env.pop("NOTIFY_SOCKET", None)
    java_keys = set(EXPECTED) | {"USERNAME", "PASSWORD", "REMOTING_ENDPOINT", "REMOTING_TLS", "REMOTING_PORT",
                                 "REMOTING_INSTANCE", "REMOTING_PRODUCER_GROUP", "CANCEL_TOPIC", "CANCEL_GROUP",
                                 "REMOTING_TOKEN"}
    java_env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TZ": "UTC", **{
        "GSPLAT_MQ_" + key: env["GSPLAT_MQ_" + key] for key in java_keys}}
    for key in ("GSPLAT_MQ_CLAIM_AGENT", "GSPLAT_MQ_AGENT_FROM_MIN"):
        if key in env:
            java_env[key] = env[key]
    classes = Path(__file__).resolve().parent / "classes"
    if not classes.is_dir() and env.get("GSPLAT_MQ_CLAIM_AGENT", "0") == "0":
        classes = ROOT / "classes"
    pin = ROOT / "verified-peer.crt"
    java = ["java", "-XX:ActiveProcessorCount=2", "-Xmx256m", f"-Duser.home={ROOT}",
            f"-Dtls.config.file={ROOT / 'no-external-tls-config'}", "-Dtls.test.mode.enable=false",
            "-Dtls.client.authServer=true", f"-Dtls.client.trustCertPath={pin}",
            "-cp", f"{classes}:{SDK}/*"]
    if subprocess.check_output(java + ["RemotingAdapter", "--version"], text=True, env=java_env,
                                   timeout=6).strip() != "rocketmq-client 5.5.1":
        raise RuntimeError("Incorrect RocketMQ SDK")
    def check_routes():
        tls_pin()
        subprocess.run(java + ["AdapterRouteProbe", ENDPOINT], check=True, env=java_env, timeout=22)

    def start_adapter():
        check_routes()
        if STOPPED:
            raise RuntimeError("Supervisor stopping")
        return subprocess.Popen(java + ["RemotingAdapter"], env=java_env)

    if sys.argv[1:]:
        check_routes()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 18767))
        return 0
    if os.environ.get("GSPLAT_MQ_TRANSPORT") != "remoting":
        raise ValueError("Unexpected transport")
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    bridge = None
    try:
        bridge = subprocess.Popen([sys.executable, "-m", "gsplat_service.rocketmq_bridge"], env=env)
        wait_for_http(bridge, 18766, "/_remoting/tasks/startup-check")
        return supervise(bridge, start_adapter)
    finally:
        terminate(bridge)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AssertionError, OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        print(f"Remoting supervisor stopped: {type(exc).__name__} at {datetime.now().isoformat()}",
              file=sys.stderr, flush=True)
        raise SystemExit(1) from None
