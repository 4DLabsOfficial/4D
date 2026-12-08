"""Reuse COLMAP's official serialized *registered-source* retrieval index.

Only vocab_tree_retriever supports skipping images already in a saved index.
Do NOT substitute this index into vocab_tree_matcher: its official pairing
implementation unconditionally adds all images again. No candidate/feature,
query, geometric verification, loop or thread parameters are changed here.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import uuid
from pathlib import Path


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def value(args, flag, default=None):
    found = []
    for i, item in enumerate(args):
        if item == flag:
            if i + 1 >= len(args) or args[i + 1].startswith("--"):
                raise ValueError("Missing retrieval option")
            found.append(args[i + 1])
        elif item.startswith(flag + "="):
            found.append(item.split("=", 1)[1])
    if len(found) > 1:
        raise ValueError("Ambiguous retrieval option")
    return found[0] if found else default


def replace(args, flag, replacement):
    result = []
    index = 0
    while index < len(args):
        if args[index] == flag:
            index += 2
        elif args[index].startswith(flag + "="):
            index += 1
        else:
            result.append(args[index])
            index += 1
    return result + [flag, str(replacement)]


def stream_engine(args, on_line):
    """Preserve native diagnostics and cancellation while observing index close."""
    command = [
        sys.executable,
        str(Path(__file__).with_name("recapture_colmap_engine.py")),
        "--uncached-engine",
        *args,
    ]
    child = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    def stop(signum, _):
        if child.poll() is None:
            child.send_signal(signum)
        raise SystemExit(128 + signum)

    previous = {
        sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        for line in child.stdout:
            print(line, end="", flush=True)
            on_line(line)
        return child.wait()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def run_cached(args, environment, *, execute=stream_engine):
    """Return None for untouched commands, otherwise the native exit code."""
    source = environment.get("SPLATCAPTURE_RECAPTURE_SOURCE_IDENTITY", "")
    execution = environment.get("SPLATCAPTURE_RECAPTURE_EXECUTION_IDENTITY", "")
    cache = environment.get("SPLATCAPTURE_RECAPTURE_RETRIEVAL_CACHE")
    if (
        not args
        or args[0] != "vocab_tree_retriever"
        or not cache
        or not re.fullmatch("[0-9a-f]{64}", source)
        or not re.fullmatch("[0-9a-f]{64}", execution)
        or any(a in {"-h", "--help", "--version"} for a in args)
        or value(args, "--output_index_path") is not None
    ):
        return None
    vocab = Path(value(args, "--vocab_tree_path")).resolve(strict=True)
    registered = Path(value(args, "--database_image_list_path")).read_bytes()
    # Parent source identity pins the original DB and IDs/descriptors. The
    # actual registered list and original vocabulary are pinned separately.
    key = {
        "version": 1,
        "source": source,
        "execution": execution,
        "registered_sha256": hashlib.sha256(registered).hexdigest(),
        "vocabulary_sha256": digest(vocab),
        "max_num_features": value(args, "--max_num_features", "-1"),
        "num_checks": value(args, "--num_checks", "64"),
        "num_threads": value(args, "--num_threads", "1"),
    }
    root = Path(cache)
    if not root.is_absolute() or root == Path("/") or root.is_symlink():
        raise ValueError("Explicit private retrieval cache directory required")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = (
        root / hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    )
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("Retrieval cache entry cannot be a symlink")
    index = directory / "index.bin"
    receipt = directory / "index.json"
    with (directory / "index.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (
            receipt.is_file()
            and not receipt.is_symlink()
            and index.is_file()
            and not index.is_symlink()
        ):
            try:
                previous = json.loads(receipt.read_text())
            except (OSError, ValueError):
                previous = {}
            if previous.get("identity") == key and previous.get("sha256") == digest(
                index
            ):
                print(
                    "[SplatCapture retrieval-cache] verified source index hit; queries unchanged",
                    file=sys.stderr,
                    flush=True,
                )
                fcntl.flock(lock, fcntl.LOCK_UN)
                return execute(
                    replace(args, "--vocab_tree_path", index), lambda _: None
                )
        # Preserve invalid/stale cache evidence; never overwrite arbitrary bytes.
        for existing in [index, receipt]:
            if existing.exists() or existing.is_symlink():
                existing.rename(
                    existing.with_name(existing.name + ".rejected-" + uuid.uuid4().hex)
                )
        pending = directory / ("index.pending-" + uuid.uuid4().hex)
        published = False

        def publish():
            nonlocal published
            if published:
                return
            if not pending.is_file() or pending.is_symlink():
                raise ValueError("COLMAP did not write a source index")
            with pending.open("rb") as file:
                os.fsync(file.fileno())
            identity = {
                "identity": key,
                "sha256": digest(pending),
                "bytes": pending.stat().st_size,
            }
            pending.rename(index)
            temporary = directory / ("index.receipt-" + uuid.uuid4().hex)
            temporary.write_text(json.dumps(identity, sort_keys=True) + "\n")
            temporary.rename(receipt)
            published = True
            fcntl.flock(lock, fcntl.LOCK_UN)

        def observe(line):
            # Official COLMAP writes/closes output_index_path BEFORE it logs
            # the first query. Release other same-source jobs at that boundary.
            if "Querying for image " in line:
                publish()

        try:
            print(
                "[SplatCapture retrieval-cache] source index miss; native indexing/query options unchanged",
                file=sys.stderr,
                flush=True,
            )
            result = execute(args + ["--output_index_path", str(pending)], observe)
            if result == 0:
                publish()
            return result
        finally:
            pending.unlink(missing_ok=True)  # only our own unpublished scratch file
