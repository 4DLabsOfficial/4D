"""CPU-only decoded-frame timestamp equivalence/timing check (no packet shortcut)."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threads", type=int, choices=(1, 8), nargs="+", default=[1, 8])
    parser.add_argument("--seconds", type=float)
    args = parser.parse_args()
    if not args.video.is_file() or (args.seconds is not None and args.seconds <= 0):
        parser.error("existing video and positive sample duration required")
    args.output.mkdir(parents=True, exist_ok=True)
    hashes = []
    results = []
    for threads in args.threads:
        command = ["ffprobe", "-v", "error", "-threads", str(threads),
                   "-select_streams", "v:0", "-show_frames", "-show_entries",
                   "frame=best_effort_timestamp_time,pkt_duration_time,duration_time",
                   "-of", "json"]
        if args.seconds is not None:
            command += ["-read_intervals", f"%+{args.seconds}"]
        command += [str(args.video.resolve())]
        started = time.monotonic()
        frames = json.loads(subprocess.check_output(command, text=True))["frames"]
        elapsed = time.monotonic() - started
        # Side-data may describe decoder internals; compare only playback semantics.
        timeline = [{key: frame.get(key) for key in (
            "best_effort_timestamp_time", "pkt_duration_time", "duration_time",
        )} for frame in frames]
        digest = hashlib.sha256(json.dumps(timeline, sort_keys=True).encode()).hexdigest()
        hashes.append(digest)
        (args.output / f"threads-{threads}-frames.json").write_text(json.dumps(timeline))
        result = {"threads": threads, "seconds": elapsed, "frames": len(frames),
                  "timeline_sha256": digest}
        results.append(result)
        print(json.dumps(result), flush=True)
    report = {"source": str(args.video.resolve()), "sample_seconds": args.seconds,
              "results": results, "equivalent": len(set(hashes)) == 1 if len(hashes) > 1 else None,
              "limitation": "Shared server timing, not an isolated performance benchmark"}
    (args.output / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")
    if report["equivalent"] is False:
        raise SystemExit("decoded-frame timelines differ")


if __name__ == "__main__":
    main()
