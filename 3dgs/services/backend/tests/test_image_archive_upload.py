import io
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image

from gsplat_service.image_datasets import IMAGE_DATASET_TYPE, extract_image_archive
from gsplat_service.models import Upload


def picture():
    stream = io.BytesIO()
    Image.new("RGB", (32, 24), "green").save(stream, format="PNG")
    return stream.getvalue()


def archive(path, names=("scene/images/01.png", "scene/images/02.png")):
    with zipfile.ZipFile(path, "w") as bundle:
        for name in names:
            bundle.writestr(name, picture())
    return path


def test_extract_and_owned_source(tmp_path):
    path = archive(tmp_path / "input.zip")
    output = tmp_path / "managed.images"
    report = extract_image_archive(path, output, 100000)
    assert report["image_count"] == 2
    assert sorted(p.name for p in output.glob("*.png")) == ["01.png", "02.png"]
    assert path.exists()


def test_concurrent_and_restart_validation_reuses_identical_archive(tmp_path):
    path = archive(tmp_path / "input.zip")
    output = tmp_path / "images"
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: extract_image_archive(path, output, 100000), range(8)))
    assert all(result == results[0] for result in results)
    assert extract_image_archive(path, output, 100000) == results[0]


@pytest.mark.parametrize(
    "names",
    [
        ("../01.png", "02.png"),
        ("/01.png", "02.png"),
        ("a/01.png", "b/02.png"),
        ("01.png", "01.png"),
        ("01.PNG", "01.png"),
        ("a\\01.png", "02.png"),
        ("single.png",),
    ],
)
def test_reject_unsafe_or_ambiguous_archive(tmp_path, names):
    path = archive(tmp_path / "bad.zip", names)
    with pytest.raises(ValueError):
        extract_image_archive(path, tmp_path / "out", 100000)
    assert not (tmp_path / "out").exists()


def test_reject_links_size_and_bad_pixels(tmp_path):
    path = archive(tmp_path / "images.zip")
    with pytest.raises(ValueError, match="size limit"):
        extract_image_archive(path, tmp_path / "out", 5)
    with zipfile.ZipFile(path, "a") as bundle:
        link = zipfile.ZipInfo("link.png")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        bundle.writestr(link, "01.png")
    with pytest.raises(ValueError, match="links"):
        extract_image_archive(path, tmp_path / "out", 100000)
    broken = tmp_path / "broken.zip"
    with zipfile.ZipFile(broken, "w") as bundle:
        bundle.writestr("01.png", b"not a photo")
        bundle.writestr("02.png", picture())
    with pytest.raises(OSError):
        extract_image_archive(broken, tmp_path / "out", 100000)
    assert not (tmp_path / "out").exists()


def test_zip_reservation_complete_queue_and_delete(service, auth_headers, tmp_path):
    client, settings, queued = service
    source = archive(tmp_path / "photos.zip")
    response = client.post(
        "/api/v1/uploads",
        headers=auth_headers,
        json={
            "filename": "photos.zip",
            "size_bytes": source.stat().st_size,
            "content_type": "application/zip",
        },
    )
    assert response.status_code == 201, response.text
    upload_id = response.json()["id"]
    (settings.upload_dir / upload_id).write_bytes(source.read_bytes())
    with client.app.state.session_factory() as session:
        upload = session.get(Upload, upload_id)
        upload.status = "uploaded"
        session.commit()
    url = f"/api/v1/uploads/{upload_id}/complete"
    response = client.post(url, headers=auth_headers)
    assert response.status_code == 200, response.text
    assert response.json()["content_type"] == IMAGE_DATASET_TYPE
    assert response.json()["probe"]["image_count"] == 2
    assert client.post(url, headers=auth_headers).status_code == 200
    job = client.post("/api/v1/jobs", headers=auth_headers, json={"upload_id": upload_id})
    assert job.status_code == 202, job.text
    assert job.json()["input_kind"] == "images"
    assert queued == [job.json()["id"]]
    # A queued job protects the archive and the extracted images from deletion.
    assert client.delete(f"/api/v1/jobs/{queued[0]}", headers=auth_headers).status_code == 409
    assert Path(settings.upload_dir / f"{upload_id}.images").is_dir()
