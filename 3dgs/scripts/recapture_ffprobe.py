#!/usr/bin/env python3
"""Give the pinned core actual decoded frame indices, not MP4 packet counts.

An MP4 edit list may legitimately hide preroll pictures after a stream-copy
trim. Its nb_frames then differs from the sequence FFmpeg's select(n) sees.
Keep the original encoded bytes, timestamps, orientation and native selection
algorithm; only reconcile nb_frames with the same decoder's nb_read_frames.
The normal-generation ffprobe entrypoint is never changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

FFPROBE = Path("/usr/bin/ffprobe")
# A first HEVC inventory can take several minutes on CPU. This is a bounded
# I/O deadline, not a frame-count shortcut or an algorithm parameter.
FRAME_INVENTORY_TIMEOUT_SECONDS = 1800


def decoded_counts(document: dict) -> dict[str, int]:
    result = {}
    for stream in document.get("streams", []):
        if stream.get("codec_type") != "video":
            continue
        count = str(stream.get("nb_read_frames", ""))
        if not count.isdecimal() or int(count) < 1:
            raise ValueError("no complete decoded video frame inventory")
        result[str(stream["index"])] = int(count)
    if not result:
        raise ValueError("no decoded video track")
    return result


def reconcile(document: dict, counts: dict[str, int]) -> list[dict]:
    changed = []
    for stream in document.get("streams", []):
        key = str(stream.get("index"))
        if stream.get("codec_type") == "video":
            count = counts.get(key)
            if not isinstance(count, int) or count < 1:
                raise ValueError("decoded inventory does not cover this video track")
            old = stream.get("nb_frames")
            stream["nb_frames"] = str(count)
            if old != str(count):
                changed.append(
                    {"stream": key, "container_frames": old, "decoded_frames": count}
                )
    return changed


def main() -> int:
    args = sys.argv[1:]
    if (
        "-show_streams" not in args
        or not args
        or Path(args[-1]).suffix.lower() not in {".mp4", ".mov"}
    ):
        os.execv(str(FFPROBE), [str(FFPROBE), *args])
    source = Path(args[-1]).resolve(strict=True)
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    cache = Path(os.environ["XDG_CACHE_HOME"]) / "decoded-frame-inventory"
    cache.mkdir(parents=True, exist_ok=True)
    receipt = cache / (digest.hexdigest() + ".json")
    count = None
    if receipt.is_file():
        saved = json.loads(receipt.read_text())
        if (
            saved.get("source_sha256") == digest.hexdigest()
            and saved.get("bytes") == source.stat().st_size
        ):
            count = saved["video_decoded_counts"]
    command = [str(FFPROBE), *([] if count is not None else ["-count_frames"]), *args]
    result = subprocess.run(
        command,
        capture_output=True,
        timeout=FRAME_INVENTORY_TIMEOUT_SECONDS,
        check=False,
    )
    sys.stderr.buffer.write(result.stderr)
    if result.returncode:
        sys.stdout.buffer.write(result.stdout)
        return result.returncode
    document = json.loads(result.stdout)
    if count is None:
        count = decoded_counts(document)
        temporary = receipt.with_name(receipt.name + f".{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps(
                {
                    "source_sha256": digest.hexdigest(),
                    "bytes": source.stat().st_size,
                    "video_decoded_counts": count,
                }
            )
            + "\n"
        )
        temporary.replace(receipt)
    changed = reconcile(document, count)
    if changed:
        print(
            "[SplatCapture recapture] actual decoded frame inventory: "
            + json.dumps(changed),
            file=sys.stderr,
        )
    print(json.dumps(document))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
