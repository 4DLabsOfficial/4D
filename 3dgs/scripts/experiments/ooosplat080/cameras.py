"""Bind v0.8 source names to the real video timeline, including absent views.

Run with the installed PyCOLMAP ABI. Dataset is a preview-only COLMAP
undistortion of the actual training dataset; PLY/coordinates are not changed.
"""
import json
from pathlib import Path
import subprocess
import sys


def timeline_records(reconstruction,dataset,timestamps,duration,prepared):
    """Use an already SHA-bound full source PTS table, never ordinal/FPS guesses."""
    import numpy as np
    if not np.isfinite(duration) or duration<=0 or len(timestamps)!=prepared:
        raise ValueError('Incomplete real-video timeline')
    if any(not np.isfinite(t) or t<0 or t>=duration for t in timestamps.values()):
        raise ValueError('Video timestamp outside the original presentation timeline')
    registered=[image for image in reconstruction.images.values() if image.has_pose]
    if not registered or not {image.name for image in registered}<=set(timestamps):
        raise ValueError('Training camera absent from the full real-video timeline')
    views=[]
    for image in sorted(registered,key=lambda image:timestamps[image.name]):
        camera=reconstruction.cameras[image.camera_id]
        if camera.model_name=='PINHOLE':
            fx,fy,cx,cy=camera.params[:4]
        elif camera.model_name=='SIMPLE_PINHOLE':
            fx,cx,cy=camera.params[:3]
            fy=fx
        else:
            raise ValueError('Preview requires paired undistorted pinhole RGB/calibration')
        matrix=np.eye(4)
        matrix[:3]=image.cam_from_world().matrix()
        views.append({'name':image.name,'path':str(dataset/'images'/image.name),'width':camera.width,
            'height':camera.height,'K':[[float(fx),0,float(cx)],[0,float(fy),float(cy)],[0,0,1]],
            'w2c':matrix.tolist(),'camera_id':image.camera_id,'camera_model':camera.model_name,
            'timestamp':timestamps[image.name]})
    return {'views':views,'duration':duration,'timing':'exact_original_video_presentation_timestamps',
        'input_kind':'video','frame_timestamps':timestamps,'prepared_frames':prepared,
        'coordinate_transform':'none; paired COLMAP undistortion preserves source world coordinates'}


def from_timeline():
    import pycolmap
    dataset,identity_path,destination=map(Path,sys.argv[2:])
    from artifact_io import digest,save
    inputs=json.loads(identity_path.read_text())
    if inputs['source_hashes']!={p:digest(Path(p)) for p in inputs['source_hashes']}:
        raise ValueError('Full-timeline source identity changed')
    sparse=dataset/('sparse' if (dataset/'sparse/cameras.bin').is_file() else 'sparse/0')
    reconstruction=pycolmap.Reconstruction(sparse)
    record=timeline_records(reconstruction,dataset,inputs['frame_timestamps'],inputs['duration'],len(inputs['ordered_images']))
    save(destination,record)
    print(json.dumps({'registered_images':len(record['views']),'preview_seconds':record['duration']}))


def timestamp_probe_command(source):
    # Match the online helper's bounded decoder parallelism. ffprobe defaults
    # to one decoding thread here, making a full long-video timestamp scan
    # much slower than the completed SfM/Brush stage suggests.
    return ["ffprobe", "-v", "error", "-threads", "8", "-select_streams", "v:0",
        "-show_frames", "-show_entries", "frame=best_effort_timestamp_time,duration_time,pkt_duration_time",
        "-of", "json", str(source)]


def main():
    import numpy as np
    import pycolmap

    project, dataset, source, inventory_path, destination = map(Path, sys.argv[1:])
    state = json.loads((project / "state.json").read_text())
    inventory = json.loads(inventory_path.read_text())
    sources = [source for source in state["inputs"]["sources"] if source["id"] == "video-frames"]
    if len(sources) != 1:
        raise ValueError("Missing actual native source checkpoint")
    checkpoint = sources[0]
    if len(checkpoint["names"]) != len(inventory) or len(checkpoint["originals"]) != len(inventory):
        raise ValueError("Incomplete native source-name mapping")
    by_original = {record["name"]: record for record in inventory}
    probe = json.loads(subprocess.check_output(timestamp_probe_command(source), text=True))
    frames = probe["frames"]
    pts = [float(frame["best_effort_timestamp_time"]) for frame in frames]
    info = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate", "-of", "json", str(source)], text=True))
    num, den = map(float, info["streams"][0]["avg_frame_rate"].split("/"))
    duration = pts[-1] - pts[0] + float(frames[-1].get("duration_time")
        or frames[-1].get("pkt_duration_time") or den / num)
    timestamps = {name: pts[by_original[Path(original).name]["source_frame_index"]] - pts[0]
        for name, original in zip(checkpoint["names"], checkpoint["originals"])}
    sparse = dataset / ("sparse" if (dataset / "sparse/cameras.bin").is_file() else "sparse/0")
    if not (sparse / "cameras.bin").is_file():
        raise ValueError("Missing COLMAP preview model")
    reconstruction = pycolmap.Reconstruction(sparse)
    if not reconstruction.images or not set(image.name for image in reconstruction.images.values()) <= set(timestamps):
        raise ValueError("Training camera absent from the exact real-video timeline")
    views = []
    for image in sorted(reconstruction.images.values(), key=lambda image: timestamps[image.name]):
        camera = reconstruction.cameras[image.camera_id]
        if camera.model_name not in {"SIMPLE_PINHOLE", "PINHOLE"}:
            raise ValueError("Preview must use paired COLMAP-undistorted cameras/images")
        if camera.model_name == "PINHOLE":
            fx, fy, cx, cy = camera.params[:4]
        else:
            fx, cx, cy = camera.params[:3]
            fy = fx
        matrix = np.eye(4)
        matrix[:3, :] = image.cam_from_world().matrix()
        views.append({"name": image.name, "path": str(dataset / "images" / image.name),
            "width": camera.width, "height": camera.height,
            "K": [[float(fx), 0, float(cx)], [0, float(fy), float(cy)], [0, 0, 1]],
            "w2c": matrix.tolist(), "camera_id": image.camera_id, "camera_model": camera.model_name,
            "timestamp": timestamps[image.name]})
    destination.write_text(json.dumps({"views": views, "duration": duration, "timing": "exact_original_video_presentation_timestamps",
        "input_kind": "video", "frame_timestamps": timestamps, "prepared_frames": len(inventory),
        "coordinate_transform": "none; preview-only COLMAP undistortion preserves original PLY gauge"}, indent=2) + "\n")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from ooosplat_sfm_diagnostics import write_reports
    write_reports(reconstruction, checkpoint["names"], timestamps,
                  destination.with_name("sfm-diagnostics.json"), temporal=True)
    print(json.dumps({"registered_images": len(views), "preview_seconds": duration}))


if __name__ == "__main__":
    if len(sys.argv)>1 and sys.argv[1]=='from-timeline':
        from_timeline()
    else:
        main()
