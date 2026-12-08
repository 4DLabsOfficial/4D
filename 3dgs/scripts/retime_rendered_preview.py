#!/usr/bin/env python3
"""Repair an old one-render-per-camera preview on CPU, without retraining."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from preview_timing import presentation_counts, source_timeline


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--camera-metadata", type=Path, required=True)
    parser.add_argument("--frame-manifest", type=Path, required=True)
    parser.add_argument("--source-video", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fps", type=float, default=30)
    args = parser.parse_args()
    if args.output.exists() or args.output.with_suffix(".json").exists():
        raise SystemExit("Refusing to overwrite an existing output")
    metadata = json.loads(args.camera_metadata.read_text())
    if metadata.get("playback_timeline"):
        raise SystemExit("Input metadata already has source-time playback")
    frames = metadata["frames"]
    timeline = source_timeline([f["image_name"] for f in frames],
                               args.frame_manifest, args.source_video)
    counts = presentation_counts(timeline["source_times_seconds"],
                                  timeline["duration_seconds"], args.fps)
    info = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
        "-show_entries", "stream=width,height,nb_read_frames", "-of", "json", str(args.input),
    ], text=True))["streams"][0]
    if int(info["nb_read_frames"]) != len(frames):
        raise SystemExit("Preview frame count does not match camera metadata")
    width, height = int(info["width"]), int(info["height"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    decoder = subprocess.Popen([
        "ffmpeg", "-v", "error", "-i", str(args.input), "-map", "0:v:0",
        "-threads", "2", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ], stdout=subprocess.PIPE)
    encoder = subprocess.Popen([
        "ffmpeg", "-n", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", str(args.fps), "-i", "-", "-an",
        "-c:v", "libx264", "-threads", "2", "-preset", "fast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(args.output),
    ], stdin=subprocess.PIPE)
    try:
        for count in counts:
            frame = decoder.stdout.read(width * height * 3)
            if len(frame) != width * height * 3:
                raise RuntimeError("Unexpected end of preview video")
            for _ in range(count):
                encoder.stdin.write(frame)
        encoder.stdin.close()
        decoder.stdout.close()
        if decoder.wait() or encoder.wait():
            raise RuntimeError("ffmpeg failed")
    finally:
        for process in (decoder, encoder):
            if process.poll() is None:
                process.terminate()
                process.wait()
    metadata.update(playback_timeline=timeline, fps=args.fps,
                    encoded_frames=sum(counts), duration_seconds=sum(counts) / args.fps,
                    retimed_from=str(args.input))
    for frame, count in zip(frames, counts):
        frame["encoded_frame_count"] = count
    args.output.with_suffix(".json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(f"Normal-speed preview: {sum(counts) / args.fps:.3f}s -> {args.output}")


if __name__ == "__main__":
    main()
