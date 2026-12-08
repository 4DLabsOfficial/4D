"""Render every registered old/new observation in the newly trained gauge."""

import json
import math
import sys
from pathlib import Path


def base_timestamps(base, source_project=None):
    """Recover real times for old frames first registered by this recapture.

    Older previews stored only registered cameras. The main-map ordering
    receipt already records every selected video's source time, including the
    old unregistered frames. Reuse it; never spread missing frames uniformly.
    """
    times = {
        name: float(value) for name, value in base.get("frame_timestamps", {}).items()
    }
    times.update({view["name"]: float(view["timestamp"]) for view in base["views"]})
    if source_project is not None:
        for relative in (
            "work/colmap/splatcapture-main-first/order.json",
            "work/colmap/splatcapture-two-level/order.json",
        ):
            receipt = Path(source_project) / relative
            if not receipt.is_file():
                continue
            order = json.loads(receipt.read_text())
            stored = order.get("source_timestamps_seconds", {})
            if not isinstance(stored, dict):
                raise TypeError("invalid original frame timing receipt")
            for name, value in stored.items():
                timestamp = float(value)
                if not math.isfinite(timestamp) or timestamp < 0:
                    raise ValueError("invalid original frame timestamp")
                times.setdefault(name, timestamp)
    return times


def main():
    import numpy as np
    import pycolmap

    project, base_views, selection, output = map(Path, sys.argv[1:])
    raw = json.loads((project / "project.json").read_text())
    state = json.loads((project / "state.json").read_text())
    recipe = state["reshoot"]["recipe"]
    base = json.loads(base_views.read_text())
    duration = float(base["duration"])
    times = base_timestamps(base, (raw.get("reshoot") or {}).get("sourceProjectPath"))
    snapshots = sorted(
        p.name
        for p in Path(raw["sourcePath"]).iterdir()
        if p.suffix.lower() in {".png", ".jpg", ".jpeg"}
    )
    if len(snapshots) != len(recipe["newNames"]):
        raise ValueError("new frame identity mapping is incomplete")
    if selection.is_file():
        plan = json.loads(selection.read_text())
        records = {v["filename"]: v for v in plan["images"]}
        origins = json.loads((project / "source/image-origins.json").read_text())
        for name, snapshot in zip(recipe["newNames"], snapshots):
            original = Path(origins[snapshot]["path"]).name
            times[name] = duration + records[original]["nominal_timestamp_seconds"]
        added_duration = float(plan["original_probe"]["duration"])
        timing = "Original scan timeline plus recapture video timeline; recapture timestamps are estimated from source frame indices and FPS"
    else:
        times.update(
            {name: duration + i * 0.5 for i, name in enumerate(recipe["newNames"])}
        )
        added_duration = len(snapshots) * 0.5
        timing = "Original scan timeline plus 0.5 seconds per added image; not an actual video capture duration"
    data = project / "work/brush/dataset-undistorted"
    if not (data / "splatcapture-undistorted.json").is_file():
        raise ValueError("paired image/camera training geometry is missing")
    model = pycolmap.Reconstruction(data / "sparse/0")
    views = []
    for image in model.images.values():
        if image.name not in times:
            raise ValueError(
                f"No recorded timestamp for registered frame: {image.name}; "
                "restore the original frame-order receipt, do not invent a trajectory"
            )
        camera = model.cameras[image.camera_id]
        if camera.model_name != "PINHOLE":
            raise ValueError("recapture paired dataset must use PINHOLE cameras")
        fx, fy, cx, cy = camera.params
        matrix = np.eye(4)
        matrix[:3, :] = image.cam_from_world().matrix()
        views.append(
            {
                "name": image.name,
                "path": str(data / "images" / image.name),
                "width": camera.width,
                "height": camera.height,
                "K": [[float(fx), 0, float(cx)], [0, float(fy), float(cy)], [0, 0, 1]],
                "w2c": matrix.tolist(),
                "timestamp": times[image.name],
            }
        )
    views.sort(key=lambda row: row["timestamp"])
    output.write_text(
        json.dumps(
            {
                "views": views,
                "duration": duration + added_duration,
                "input_kind": base.get("input_kind", "video"),
                "timing": timing,
                "frame_timestamps": times,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
