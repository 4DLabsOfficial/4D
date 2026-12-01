import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture
def adapter():
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location(
        "recapture_pipeline", scripts / "recapture_pipeline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    sys.path.remove(str(scripts))


def test_normal_image_dataset_inventory_is_not_a_photo(adapter, tmp_path):
    for name in ["first.jpg", "second.png", "manifest.json", ".image-dataset.json", "order.csv"]:
        (tmp_path / name).write_bytes(b"fixture")
    assert [p.name for p in adapter.prepared_images(tmp_path)] == ["first.jpg", "second.png"]


def test_unsupported_webp_is_not_silently_dropped(adapter, tmp_path):
    for name in ["first.jpg", "second.png", "third.webp"]:
        (tmp_path / name).touch()
    with pytest.raises(ValueError):
        adapter.prepared_images(tmp_path)


def test_input_budget_is_the_selected_photographs_not_metadata(adapter, tmp_path):
    (tmp_path / "only.jpg").touch()
    (tmp_path / "manifest.json").touch()
    with pytest.raises(ValueError):
        adapter.prepared_images(tmp_path)


def test_production_entrypoint_has_only_joint_sfm_route(adapter):
    source = Path(adapter.__file__).read_text()
    assert "recapture_joint_pipeline import main" in source
    assert "RecaptureManager" not in source
    assert "TrainingMode" not in source


def test_joint_pipeline_explicitly_uses_local_gpu_and_no_warm_initializer():
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    text = (scripts / "recapture_joint_pipeline.py").read_text()
    assert 'OOOSPLAT_LOCAL_BA_PROFILE="caspar-local-v1"' in text
    assert '"training_initialization": "sfm"' in text
    assert "options.model_condition" not in text
    assert "options.camera_relation" not in text
    assert "RecaptureManager(" not in text


def test_local_gpu_profile_is_forwarded_to_the_owned_systemd_task():
    source = Path(__file__).resolve().parents[1] / "src/gsplat_service/ooosplat_pool.py"
    assert '"OOOSPLAT_LOCAL_BA_PROFILE",' in source.read_text()
