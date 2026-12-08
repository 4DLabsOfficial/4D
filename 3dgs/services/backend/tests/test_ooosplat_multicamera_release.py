from pathlib import Path

import pytest


@pytest.fixture
def pipeline(monkeypatch):
    import importlib.util

    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "multicamera_release_pipeline", scripts / "ooosplat_pipeline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_phone_photos_share_intrinsics_and_keep_paired_undistortion(
    pipeline,
    tmp_path,
    monkeypatch,
):
    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    images = tmp_path / "photos"
    images.mkdir()
    clip = tmp_path / "clip.mp4"
    clip.touch()
    photos = pipeline.input_geometry_metadata(images)
    assert photos["multicamera_profile"] is None
    assert photos["camera_intrinsics_policy"] == "shared-single-camera"
    assert photos["photo_geometry_profile"] == "shared-photo-pinhole-v1"
    assert photos["camera_undistortion_requested"]
    assert photos["video_preprocess"]["mode"] == "off"
    video = pipeline.input_geometry_metadata(clip)
    assert video["multicamera_profile"] is None
    assert video["camera_intrinsics_policy"] == "shared-single-camera"
    assert video["camera_undistortion_requested"]
    assert video["video_preprocess"]["mode"] == "both"
    baseline = pipeline.input_geometry_metadata(clip, video_mode="off")
    assert not baseline["camera_undistortion_requested"]
    assert baseline["video_preprocess"]["clarity_profile"] is None


def test_explicit_mixed_camera_override_is_retained(pipeline, tmp_path, monkeypatch):
    tmp_path.mkdir(exist_ok=True)
    monkeypatch.setenv("OOOSPLAT_MULTICAMERA_PROFILE", "per-image-v1")
    photos = pipeline.input_geometry_metadata(tmp_path)
    assert photos["multicamera_profile"] == "per-image-v1"
    assert photos["camera_intrinsics_policy"] == "independent-per-image"
    assert photos["photo_geometry_profile"] is None
    environment = {"OOOSPLAT_PHOTO_GEOMETRY_PROFILE": "shared-photo-pinhole-v1"}
    pipeline.configure_input_geometry(environment, photos)
    assert environment == {"OOOSPLAT_MULTICAMERA_PROFILE": "per-image-v1"}


@pytest.mark.parametrize("suffix,mode", [(".jpg", "RGB"), (".png", "RGBA")])
def test_mixed_dimensions_automatically_select_per_image_before_native_scan(
    pipeline,
    tmp_path,
    monkeypatch,
    suffix,
    mode,
):
    from PIL import Image

    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    Image.new(mode, (97, 63)).save(tmp_path / ("00000" + suffix))
    Image.new(mode, (101, 68)).save(tmp_path / ("00001" + suffix))
    Image.new(mode, (97, 63)).save(tmp_path / ("00002" + suffix))
    geometry = pipeline.input_geometry_metadata(tmp_path)
    assert geometry["camera_intrinsics_policy"] == "independent-per-image"
    assert geometry["photo_geometry_profile"] is None
    assert geometry["camera_intrinsics_selection"]["reason"] == "mixed-image-dimensions"
    assert geometry["camera_intrinsics_selection"]["images_examined"] == 2
    environment = {"OOOSPLAT_PHOTO_GEOMETRY_PROFILE": "shared-photo-pinhole-v1"}
    pipeline.configure_input_geometry(environment, geometry)
    assert environment == {"OOOSPLAT_MULTICAMERA_PROFILE": "per-image-v1"}


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_equal_photo_dimensions_still_share_intrinsics(pipeline, tmp_path, monkeypatch, mode):
    from PIL import Image

    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    for index in range(3):
        Image.new(mode, (96, 64)).save(tmp_path / f"frame_{index:06}.png")
    geometry = pipeline.input_geometry_metadata(tmp_path)
    assert geometry["camera_intrinsics_policy"] == "shared-single-camera"
    assert geometry["camera_intrinsics_selection"]["reason"] == "shared-default"
    assert geometry["camera_intrinsics_selection"]["probe_complete"]
    assert geometry["camera_intrinsics_selection"]["images_examined"] == 3


def test_unknown_photo_override_is_rejected(pipeline, tmp_path, monkeypatch):
    monkeypatch.setenv("OOOSPLAT_MULTICAMERA_PROFILE", "unknown")
    with pytest.raises(ValueError, match="unknown photo camera profile"):
        pipeline.input_geometry_metadata(tmp_path)


@pytest.mark.parametrize(
    "format,options", [("PNG", {}), ("JPEG", {}), ("JPEG", {"progressive": True})]
)
def test_header_probe_reads_actual_dimensions_without_modifying_images(
    pipeline, tmp_path, format, options
):
    from ooosplat_multicamera import image_header_dimensions
    from PIL import Image

    source = tmp_path / ("photo.png" if format == "PNG" else "photo.jpg")
    Image.new("RGB", (99, 67)).save(source, format=format, **options)
    before = source.read_bytes()
    assert image_header_dimensions(source) == (99, 67)
    assert source.read_bytes() == before


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"not an image",
        b"\xff\xd8\xff\xe1\x00",
        b"\xff\xd8\xff\xc0\x00\x01",
        b"\x89PNG\r\n\x1a\n",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 16,
    ],
)
def test_bad_headers_are_not_a_reason_to_switch_or_delete_images(
    pipeline, tmp_path, monkeypatch, payload
):
    from PIL import Image

    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    broken = tmp_path / "00000.jpg"
    broken.write_bytes(payload)
    Image.new("RGB", (64, 48)).save(tmp_path / "00001.jpg")
    geometry = pipeline.input_geometry_metadata(tmp_path)
    assert geometry["camera_intrinsics_policy"] == "shared-single-camera"
    assert geometry["camera_intrinsics_selection"]["unreadable_headers"] == ["00000.jpg"]
    assert broken.read_bytes() == payload  # native validation still sees the invalid original


def test_header_probe_skips_jpeg_metadata_but_remains_bounded(pipeline, tmp_path):
    from ooosplat_multicamera import image_header_dimensions
    from PIL import Image

    source = tmp_path / "photo.jpg"
    Image.new("RGB", (77, 53)).save(source)
    original = source.read_bytes()
    segment = b"\xff\xe1\x00\x08" + b"ABCDEF"
    source.write_bytes(original[:2] + segment + original[2:])
    assert image_header_dimensions(source) == (77, 53)
    segment = b"\xff\xe1\xff\xff" + b"\x00" * 65533
    source.write_bytes(original[:2] + segment * 17 + original[2:])
    assert image_header_dimensions(source) is None


def test_metadata_nested_collections_and_alpha_do_not_invent_another_camera(
    pipeline, tmp_path, monkeypatch
):
    from PIL import Image

    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    Image.new("RGB", (96, 64)).save(tmp_path / "001.JPG")
    Image.new("RGBA", (96, 64)).save(tmp_path / "002.PNG")
    (tmp_path / "Cameras.txt").write_text("Untrusted supplied calibration is not injected")
    (tmp_path / "nested").mkdir()
    Image.new("RGB", (128, 72)).save(tmp_path / "nested/003.jpg")
    geometry = pipeline.input_geometry_metadata(tmp_path)
    assert geometry["camera_intrinsics_policy"] == "shared-single-camera"
    assert geometry["camera_intrinsics_selection"]["images_examined"] == 2


def test_policy_does_not_leak_to_the_next_task(pipeline, tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    mixed, shared = tmp_path / "mixed", tmp_path / "shared"
    mixed.mkdir()
    shared.mkdir()
    for root, sizes in ((mixed, [(64, 48), (65, 48)]), (shared, [(64, 48), (64, 48)])):
        for index, size in enumerate(sizes):
            Image.new("RGB", size).save(root / f"{index}.jpg")
    import os

    parent_environment = os.environ.copy()
    assert pipeline.input_geometry_metadata(mixed)["multicamera_profile"] == "per-image-v1"
    assert pipeline.input_geometry_metadata(shared)["multicamera_profile"] is None
    assert os.environ == parent_environment


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("quality", ["fast", "balanced", "high"])
def test_local_app_import_and_job_source_apply_the_same_automatic_policy(
    pipeline,
    service,
    auth_headers,
    tmp_path,
    monkeypatch,
    mixed,
    quality,
):
    from PIL import Image

    from gsplat_service.image_datasets import prepare_job_source

    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    client, settings, queued = service
    settings.image_dataset_import_root = tmp_path / "collections"
    root = settings.image_dataset_import_root / "photos"
    root.mkdir(parents=True)
    for index, size in enumerate([(64, 48), (65 if mixed else 64, 48)]):
        Image.new("RGBA", size).save(root / f"{index}.png")
    imported = client.post(
        "/api/v1/admin/image-datasets",
        headers=auth_headers,
        json={"relative_path": "photos", "name": "Camera policy test"},
    )
    assert imported.status_code == 201, imported.text
    upload_id = imported.json()["id"]
    submitted = client.post(
        "/api/v1/jobs", headers=auth_headers, json={"upload_id": upload_id, "quality": quality}
    )
    assert submitted.status_code == 202, submitted.text
    assert submitted.json()["quality"] == quality
    assert queued == [submitted.json()["id"]]
    work = tmp_path / "job-source"
    work.mkdir()
    source = prepare_job_source(
        settings.upload_dir / upload_id,
        settings.upload_dir,
        work,
        image_dataset=True,
        extension=".images",
    )
    geometry = pipeline.input_geometry_metadata(source)
    assert geometry["camera_intrinsics_policy"] == (
        "independent-per-image" if mixed else "shared-single-camera"
    )
    for original in root.glob("*.png"):
        assert (source / original.name).read_bytes() == original.read_bytes()


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("quality", ["fast", "balanced", "high"])
def test_cloud_app_image_zip_worker_source_applies_the_same_automatic_policy(
    pipeline,
    tmp_path,
    monkeypatch,
    mixed,
    quality,
):
    import io
    import zipfile

    from PIL import Image
    from test_external_images import accept, download_client, image_request, make_service

    from gsplat_service.external_protocol import ExternalJobIO
    from gsplat_service.image_datasets import MIN_NEW_RECONSTRUCTION_PHOTOS

    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    archive = tmp_path / "photos.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for index in range(MIN_NEW_RECONSTRUCTION_PHOTOS):
            size = (65 if mixed and index == 1 else 64, 48)
            stream = io.BytesIO()
            Image.new("RGB", size).save(stream, "JPEG")
            bundle.writestr(f"images/{index}.jpg", stream.getvalue())
    client, settings, _ = make_service(tmp_path)
    body = image_request(archive, quality=quality)
    download_client(monkeypatch, body, archive.read_bytes())
    with client:
        job_id = accept(client, body)
        source = ExternalJobIO(settings, client.app.state.session_factory).download_source(
            job_id,
            settings.jobs_dir / job_id / "source",
        )
        geometry = pipeline.input_geometry_metadata(source)
        assert geometry["camera_intrinsics_policy"] == (
            "independent-per-image" if mixed else "shared-single-camera"
        )
        with zipfile.ZipFile(archive) as bundle:
            for index in range(2):
                assert (source / f"{index}.jpg").read_bytes() == bundle.read(f"images/{index}.jpg")


def test_video_cannot_inherit_photo_calibration_or_undistortion_flags(
    pipeline,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("OOOSPLAT_MULTICAMERA_PROFILE", "per-image-v1")
    clip = tmp_path / "clip.mp4"
    clip.touch()
    environment = {
        "OOOSPLAT_MULTICAMERA_PROFILE": "per-image-v1",
        "OOOSPLAT_PHOTO_GEOMETRY_PROFILE": "shared-photo-pinhole-v1",
    }
    pipeline.configure_input_geometry(environment, pipeline.input_geometry_metadata(clip))
    assert environment == {}


def test_shared_photos_select_shared_flags_in_the_existing_cli(pipeline, tmp_path, monkeypatch):
    monkeypatch.delenv("OOOSPLAT_MULTICAMERA_PROFILE", raising=False)
    environment = {"OOOSPLAT_PHOTO_GEOMETRY_PROFILE": "stale"}
    pipeline.configure_input_geometry(environment, pipeline.input_geometry_metadata(tmp_path))
    assert "OOOSPLAT_MULTICAMERA_PROFILE" not in environment
    assert environment["OOOSPLAT_PHOTO_GEOMETRY_PROFILE"] == "shared-photo-pinhole-v1"


def test_production_video_selection_defaults_do_not_break_image_uploads(pipeline, tmp_path):
    environment = {
        "OOOSPLAT_DYNAMIC_FRAME_PROFILE": "sharp-frames-best-n-2000-v1",
        "OOOSPLAT_DYNAMIC_FRAME_PLAN": "/stale/other-video.json",
        "OOOSPLAT_DYNAMIC_CLI_SHA256": "a" * 64,
    }
    pipeline.configure_input_geometry(environment, pipeline.input_geometry_metadata(tmp_path))
    assert "OOOSPLAT_DYNAMIC_FRAME_PROFILE" not in environment
    assert "OOOSPLAT_DYNAMIC_FRAME_PLAN" not in environment
    assert environment["OOOSPLAT_PHOTO_GEOMETRY_PROFILE"] == "shared-photo-pinhole-v1"


def test_production_video_selection_defaults_remain_enabled_for_video(pipeline, tmp_path):
    source = tmp_path / "input.mp4"
    source.touch()
    environment = {"OOOSPLAT_DYNAMIC_FRAME_PROFILE": "sharp-frames-best-n-2000-v1"}
    pipeline.configure_input_geometry(environment, pipeline.input_geometry_metadata(source))
    assert environment == {"OOOSPLAT_DYNAMIC_FRAME_PROFILE": "sharp-frames-best-n-2000-v1"}


@pytest.mark.parametrize("quality", ["fast", "balanced", "high"])
def test_labels_match_actual_geometry_and_keep_quality(pipeline, quality):
    image_label = pipeline.algorithm_label(quality, multicamera=True, upstream_small=True)
    assert image_label == f"ooosplat-multicamera-undistorted-colmap421-ooobrush10-{quality}"
    large_label = pipeline.algorithm_label(quality, multicamera=True, main_map_limit=500)
    assert (
        large_label
        == f"ooosplat-two-level-500-multicamera-undistorted-colmap421-ooobrush10-{quality}"
    )
    video_label = pipeline.algorithm_label(quality, multicamera=False, upstream_small=True)
    assert video_label == f"ooosplat-upstream-colmap-simple-radial-ooobrush10-{quality}"
    assert pipeline.algorithm_label(quality, multicamera=False, main_map_limit=500) == (
        f"ooosplat-two-level-500-colmap-simple-radial-ooobrush10-{quality}"
    )
    assert pipeline.algorithm_label(quality, multicamera=False, photo_undistorted=True) == (
        f"ooosplat-shared-photo-undistorted-colmap421-ooobrush10-{quality}"
    )
    assert pipeline.algorithm_label(
        quality, multicamera=False, photo_undistorted=True, main_map_limit=500
    ) == (f"ooosplat-two-level-500-shared-photo-undistorted-colmap421-ooobrush10-{quality}")
