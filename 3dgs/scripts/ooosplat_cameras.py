"""Read exactly the cameras/dataset that upstream passed to Brush."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path


def main() -> None:
    import numpy as np
    import pycolmap

    project, source, destination = map(Path, sys.argv[1:4])
    diagnostics = Path(sys.argv[4]) if len(sys.argv) == 5 else None
    if len(sys.argv) not in {4, 5}:
        raise ValueError("expected project source cameras.json [diagnostics.json]")
    dataset = project / "work/brush/dataset"
    undistorted = dataset.with_name("dataset-undistorted")
    if (undistorted / "splatcapture-undistorted.json").is_file():
        dataset = undistorted
    reconstruction = pycolmap.Reconstruction(dataset / "sparse/0")
    frames = sorted((dataset / "images").iterdir(), key=lambda p: p.name)
    names = [p.name for p in frames if p.suffix.lower() in {".jpg", ".jpeg", ".png"}]
    if source.is_dir():
        timestamps = {name: i * 0.5 for i, name in enumerate(names)}
        duration = len(names) * 0.5
        timing = "ordered_image_sequence_0.5_seconds_per_image"
    else:
        probe = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-threads",
                    "8",
                    "-select_streams",
                    "v:0",
                    "-show_frames",
                    "-show_entries",
                    "frame=best_effort_timestamp_time,duration_time,pkt_duration_time",
                    "-of",
                    "json",
                    str(source),
                ],
                text=True,
            )
        )
        pts = [float(f["best_effort_timestamp_time"]) for f in probe["frames"]]
        state = json.loads((project / "state.json").read_text())
        fps = float(state["video"]["fps"])
        duration = (
            pts[-1]
            - pts[0]
            + float(
                probe["frames"][-1].get("duration_time")
                or probe["frames"][-1].get("pkt_duration_time")
                or 1 / fps
            )
        )
        timestamps = {}
        for name in names:
            match = re.fullmatch(r"frame_(\d+)\.(png|jpg|jpeg)", name)
            if not match or int(match[1]) >= len(pts):
                raise RuntimeError("no decoded video timestamp for prepared frame")
            timestamps[name] = pts[int(match[1])] - pts[0]
        timing = "original_video_presentation_timestamps_full_duration"
    views = []
    for image in sorted(
        reconstruction.images.values(), key=lambda image: timestamps[image.name]
    ):
        camera = reconstruction.cameras[image.camera_id]
        if camera.model_name not in {
            "SIMPLE_RADIAL",
            "SIMPLE_PINHOLE",
            "PINHOLE",
            "RADIAL",
        }:
            raise RuntimeError(f"unsupported Brush camera model {camera.model_name}")
        # Match Brush's COLMAP reader: focal/principal point, no radial warp.
        params = camera.params
        if camera.model_name == "PINHOLE":
            fx, fy, cx, cy = params[:4]
        else:
            fx, cx, cy = params[:3]
            fy = fx
        matrix = np.eye(4)
        matrix[:3, :] = image.cam_from_world().matrix()
        views.append(
            {
                "name": image.name,
                "path": str(dataset / "images" / image.name),
                "width": camera.width,
                "height": camera.height,
                "K": [[float(fx), 0, float(cx)], [0, float(fy), float(cy)], [0, 0, 1]],
                "w2c": matrix.tolist(),
                "camera_id": image.camera_id,
                "camera_model": camera.model_name,
                "timestamp": timestamps[image.name],
            }
        )
    destination.write_text(
        json.dumps(
            {
                "views": views,
                "duration": duration,
                "timing": timing,
                "input_kind": "images" if source.is_dir() else "video",
                "prepared_frames": len(names),
                # Keep identities for not-yet-registered observations as well:
                # recapture may later recover them in the SAME original gauge.
                "frame_timestamps": timestamps,
                "coordinate_transform": "none; original Brush COLMAP coordinates",
            },
            indent=2,
        )
        + "\n"
    )
    if diagnostics is not None:
        from ooosplat_sfm_diagnostics import prepared_inventory, write_reports

        report = write_reports(
            reconstruction, prepared_inventory(project), timestamps, diagnostics,
            temporal=not source.is_dir()
        )
        report["model_path"] = str(dataset / "sparse/0")
        report["model_scope"] = "exact final, optionally undistorted COLMAP model used by Brush"
        diagnostics.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    print(
        json.dumps({"registered_cameras": len(views), "preview_seconds": duration}),
        flush=True,
    )


if __name__ == "__main__":
    main()
