"""Automatic photo camera selection and paired COLMAP undistortion."""

from __future__ import annotations

import json
import struct
import subprocess
import time
from pathlib import Path

PROFILE = "per-image-v1"
PROFILE_VARIABLE = "OOOSPLAT_MULTICAMERA_PROFILE"
VIDEO_PROFILE_VARIABLE = "OOOSPLAT_VIDEO_GEOMETRY_PROFILE"
VIDEO_PROFILE = "video-pinhole-v1"
PHOTO_PROFILE_VARIABLE = "OOOSPLAT_PHOTO_GEOMETRY_PROFILE"
PHOTO_PROFILE = "shared-photo-pinhole-v1"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}  # same inventory as the native scanner
HEADER_SCAN_LIMIT = 1024 * 1024
JPEG_SOF = {
    0xC0,
    0xC1,
    0xC2,
    0xC3,
    0xC5,
    0xC6,
    0xC7,
    0xC9,
    0xCA,
    0xCB,
    0xCD,
    0xCE,
    0xCF,
}


def image_header_dimensions(path: Path) -> tuple[int, int] | None:
    """Read PNG/JPEG dimensions without decoding pixels or needing Pillow.

    Unknown/corrupt headers are left to the existing native input validator;
    they are never removed, repaired, or interpreted as another camera.
    JPEG metadata segments are skipped, with a bound on header traversal.
    """
    with path.open("rb") as stream:
        signature = stream.read(8)
        if signature == b"\x89PNG\r\n\x1a\n":
            header = stream.read(16)
            if len(header) != 16 or header[:8] != b"\x00\x00\x00\rIHDR":
                return None
            width, height = struct.unpack(">II", header[8:])
            return (width, height) if width and height else None
        if signature[:2] != b"\xff\xd8":
            return None
        stream.seek(2)
        while stream.tell() < HEADER_SCAN_LIMIT:
            if stream.read(1) != b"\xff":
                return None
            marker = stream.read(1)
            while marker == b"\xff" and stream.tell() < HEADER_SCAN_LIMIT:
                marker = stream.read(1)
            if not marker or marker[0] in {0x00, 0xD8, 0xD9, 0xDA}:
                return None
            if marker[0] == 0x01 or 0xD0 <= marker[0] <= 0xD7:
                continue
            length_bytes = stream.read(2)
            if len(length_bytes) != 2:
                return None
            length = int.from_bytes(length_bytes, "big")
            if length < 2 or stream.tell() + length - 2 > HEADER_SCAN_LIMIT:
                return None
            if marker[0] in JPEG_SOF:
                body = stream.read(6)
                if length < 8 or len(body) != 6:
                    return None
                height, width = struct.unpack(">HH", body[1:5])
                return (width, height) if width and height else None
            stream.seek(length - 2, 1)
    return None


def photo_camera_selection(source: Path, explicit_profile: str | None = None) -> dict:
    """Share by default; switch on concrete incompatible dimensions only.

    No attempt is made to guess lens changes from scene appearance. The
    explicit per-image override still handles known mixed-camera collections
    that happen to have equal pixel dimensions. Source bytes are never changed.
    """
    if explicit_profile not in {None, "", PROFILE}:
        raise ValueError("unknown photo camera profile")
    selection = {
        "profile": PROFILE if explicit_profile == PROFILE else None,
        "reason": "explicit-per-image"
        if explicit_profile == PROFILE
        else "shared-default",
        "images_examined": 0,
        "probe_complete": False,
        "dimension_evidence": [],
        "unreadable_headers": [],
    }
    if explicit_profile == PROFILE:
        return selection
    first = None
    for path in sorted(source.iterdir()):
        if path.suffix.lower() not in IMAGE_SUFFIXES or not path.is_file():
            continue
        selection["images_examined"] += 1
        try:
            dimensions = image_header_dimensions(path)
        except OSError:
            dimensions = None
        if dimensions is None:
            if len(selection["unreadable_headers"]) < 5:
                selection["unreadable_headers"].append(path.name)
            continue
        evidence = {"file": path.name, "width": dimensions[0], "height": dimensions[1]}
        if first is None:
            first = dimensions
            selection["dimension_evidence"].append(evidence)
        elif dimensions != first:
            selection.update(profile=PROFILE, reason="mixed-image-dimensions")
            selection["dimension_evidence"].append(evidence)
            return selection
    selection["probe_complete"] = True
    return selection


def png_has_alpha(path: Path) -> bool:
    """Header-only detection; the engine wrapper has stdlib Python, not Pillow.

    FFmpeg writes RGBA PNG. Handle grayscale Alpha and indexed tRNS too,
    without decoding image payloads or importing a second imaging runtime.
    """
    with path.open("rb") as stream:
        if stream.read(8) != b"\x89PNG\r\n\x1a\n":
            return False
        while header := stream.read(8):
            if len(header) != 8:
                raise ValueError(f"truncated PNG chunk header: {path.name}")
            length, kind = struct.unpack(">I4s", header)
            if kind == b"IHDR":
                body = stream.read(length)
                if length != 13 or len(body) != 13:
                    raise ValueError(f"invalid PNG dimensions header: {path.name}")
                if body[9] in {4, 6}:
                    return True
                stream.seek(4, 1)
            elif kind == b"tRNS":
                return True
            elif kind in {b"IDAT", b"IEND"}:
                return False
            else:
                stream.seek(length + 4, 1)
    return False


def undistortion_plan(dataset: Path, profile: str = PROFILE) -> dict:
    if profile not in {PROFILE, VIDEO_PROFILE, PHOTO_PROFILE}:
        raise ValueError("unknown undistortion profile")
    dataset = dataset.resolve(strict=True)
    model = dataset / "sparse/0"
    if not all(
        (model / name).is_file()
        for name in ("cameras.bin", "images.bin", "points3D.bin")
    ):
        raise ValueError("incomplete camera model; cannot undistort")
    if not (dataset / "images").is_dir():
        raise ValueError("missing dataset images")
    target = dataset.with_name("dataset-undistorted")
    return {
        "profile": profile,
        "input_dataset": str(dataset),
        "output_dataset": str(target),
        "arguments": [
            "image_undistorter",
            "--image_path",
            str(dataset / "images"),
            "--input_path",
            str(model),
            "--output_path",
            str(target),
            "--output_type",
            "COLMAP",
            "--max_image_size",
            "-1",
            "--num_threads",
            "8",
        ],
        "additional_downsampling": False,
        "raw_dataset_retained": True,
        "camera_model_for_training": (
            "COLMAP undistorted pinhole from shared video intrinsics"
            if profile == VIDEO_PROFILE
            else "COLMAP undistorted pinhole from shared photo intrinsics"
            if profile == PHOTO_PROFILE
            else "COLMAP undistorted pinhole, one calibrated camera per view"
        ),
    }


def prepare_brush_arguments(args: list[str], environment: dict[str, str]) -> list[str]:
    profile = (
        PROFILE
        if environment.get(PROFILE_VARIABLE) == PROFILE
        else PHOTO_PROFILE
        if environment.get(PHOTO_PROFILE_VARIABLE) == PHOTO_PROFILE
        else VIDEO_PROFILE
        if environment.get(VIDEO_PROFILE_VARIABLE) == VIDEO_PROFILE
        else None
    )
    if profile is None:
        return args
    from ooosplat_engine import colmap_configuration

    dataset = Path(args[-1]).resolve(strict=True)
    plan = undistortion_plan(dataset, profile)
    target = Path(plan["output_dataset"])
    marker = target / "splatcapture-undistorted.json"
    if marker.exists():
        prior = json.loads(marker.read_text())
        if prior["input_dataset"] != str(dataset) or prior["profile"] != profile:
            raise ValueError("undistorted dataset belongs to another source")
        if not all(
            (target / "sparse/0" / name).is_file()
            for name in ("cameras.bin", "images.bin", "points3D.bin")
        ):
            raise ValueError("incomplete previously undistorted camera model")
    else:
        if target.exists():
            raise ValueError("refusing to overwrite incomplete undistorted output")
        alpha_present = any(
            png_has_alpha(path)
            for path in (dataset / "images").iterdir()
            if path.is_file() and path.suffix.lower() == ".png"
        )
        # Resolve before creating expensive/partial COLMAP outputs, not at 62%.
        if alpha_present:
            from ooosplat_geometry_runtime import geometry_environment, geometry_python

            repository = Path(__file__).resolve().parent.parent
            python = geometry_python(environment, repository)
        configuration = colmap_configuration(environment)
        native_env = environment.copy()
        native_env["LD_LIBRARY_PATH"] = configuration["library_path"]
        native_env.pop("LD_PRELOAD", None)
        started = time.monotonic()
        print(
            f"[SplatCapture geometry] {profile}: COLMAP image undistortion; all original inputs retained",
            flush=True,
        )
        subprocess.run(
            [configuration["binary"], *plan["arguments"]], check=True, env=native_env
        )
        if not all(
            (target / "sparse" / name).is_file()
            for name in ("cameras.bin", "images.bin", "points3D.bin")
        ):
            raise ValueError("undistorter did not publish a COLMAP model")
        # COLMAP publishes sparse/*.bin; the rest of this adapter expects sparse/0.
        model = target / "sparse/0"
        model.mkdir()
        for name in ("cameras.bin", "images.bin", "points3D.bin"):
            (target / "sparse" / name).rename(model / name)
        if profile in {VIDEO_PROFILE, PHOTO_PROFILE} or alpha_present:
            # COLMAP drops Alpha. Reuse the exact paired warp for transparent
            # all transparent photos too; do not infer masks or change SfM inputs.
            plan["alpha_present"] = alpha_present
            if alpha_present:
                alpha_env = geometry_environment(native_env)
                subprocess.run(
                    [
                        python,
                        str(repository / "scripts/ooosplat_video_alpha.py"),
                        str(dataset),
                        str(target),
                    ],
                    env=alpha_env,
                    check=True,
                )
                plan["alpha_undistortion"] = json.loads(
                    (target / "splatcapture-alpha-undistorted.json").read_text()
                )
        plan["seconds"] = time.monotonic() - started
        marker.write_text(json.dumps(plan, indent=2) + "\n")
    return [*args[:-1], str(target)]
