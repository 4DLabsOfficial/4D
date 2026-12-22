import json
from types import SimpleNamespace

import pytest


@pytest.fixture
def runtime(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    import ooosplat_geometry_runtime

    return ooosplat_geometry_runtime


def test_missing_default_has_actionable_error(runtime, tmp_path):
    with pytest.raises(RuntimeError, match="bootstrap_ooosplat_geometry_a100.py"):
        runtime.geometry_python({}, tmp_path)


def test_venv_entrypoint_symlink_is_not_resolved(runtime, tmp_path):
    python = tmp_path / ".venv/geometry/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to("/usr/bin/python3")
    assert runtime.geometry_python({}, tmp_path) == str(python)


def test_explicit_python_must_exist_and_be_executable(runtime, tmp_path):
    python = tmp_path / "helper-python"
    python.touch(mode=0o600)
    with pytest.raises(RuntimeError, match="not executable"):
        runtime.geometry_python({runtime.VARIABLE: str(python)}, tmp_path)
    with pytest.raises(RuntimeError, match="not executable"):
        runtime.geometry_python({runtime.VARIABLE: "relative/bin/python"}, tmp_path)


def test_probe_uses_clean_pycolmap_libraries_not_new_engine(runtime, tmp_path, monkeypatch):
    python = tmp_path / ".venv/geometry/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to("/usr/bin/python3")
    seen = []

    def probe(argv, **options):
        seen.append((argv, options))
        return SimpleNamespace(stdout=json.dumps(
            dict(python=str(python), pillow="12.1.1", numpy="2.2.6", pycolmap="4.2.0")
        ))

    monkeypatch.setattr(runtime.subprocess, "run", probe)
    result = runtime.verify_geometry_runtime(
        {"LD_LIBRARY_PATH": "/data1/3dgs/toolchains/ooosplat-060/colmap/lib", "GPU": "0"},
        tmp_path,
    )
    assert result["entrypoint"] == str(python)
    assert seen[0][0][0] == str(python)
    environment = seen[0][1]["env"]
    assert "ooosplat-060" not in environment["LD_LIBRARY_PATH"]
    assert environment["GPU"] == "0"
    assert environment["LD_PRELOAD"].endswith("libcrypto.so.3")
    assert seen[0][1]["timeout"] == 30


def test_probe_failure_is_not_silently_bypassed(runtime, tmp_path, monkeypatch):
    import subprocess

    python = tmp_path / "helper-python"
    python.symlink_to("/usr/bin/python3")

    def broken(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0], stderr="missing pycolmap")

    monkeypatch.setattr(runtime.subprocess, "run", broken)
    with pytest.raises(subprocess.CalledProcessError):
        runtime.verify_geometry_runtime({runtime.VARIABLE: str(python)}, tmp_path)


def test_validation_script_no_longer_bypasses_app_environment(runtime):
    from pathlib import Path

    script = Path(runtime.__file__).with_name("validate_ooosplat_060.py").read_text()
    assert "gsplat-postshot-preprocess" not in script
    assert "OOOSPLAT_VIDEO_GEOMETRY_PYTHON=" not in script


def test_pipeline_dependency_failure_happens_before_native_reconstruction(runtime, tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    script = Path(runtime.__file__).with_name("ooosplat_pipeline.py")
    spec = importlib.util.spec_from_file_location("geometry_preflight_pipeline", script)
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    photos, job = tmp_path / "photos", tmp_path / "job"
    photos.mkdir()
    monkeypatch.setenv("OOOSPLAT_PLAIN_SFM_PROFILE","plain-seeded-superpoint-lightglue-v1")
    def select_photos(command, **kwargs):
        assert command[1].endswith("ooosplat_photo_frames.py")
        Path(command[-2]).mkdir()
        Path(command[-1]).write_text("{}")
    monkeypatch.setattr(pipeline.subprocess,"run",select_photos)
    job.mkdir()
    monkeypatch.setenv("GPU", "0")
    monkeypatch.setattr(pipeline.sys, "argv", ["pipeline", str(photos), str(job)])
    monkeypatch.setattr(pipeline.subprocess, "check_output", lambda *a, **kw: pipeline.UPSTREAM)
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: "/usr/bin/" + name)
    launches = []
    monkeypatch.setattr(pipeline.subprocess, "Popen", lambda *a, **kw: launches.append(a))

    def missing(*args):
        raise RuntimeError("Paired Alpha geometry Python is missing")

    monkeypatch.setattr(pipeline, "verify_geometry_runtime", missing)
    with pytest.raises(RuntimeError, match="geometry Python is missing"):
        pipeline.main()
    assert launches == []
    assert not (job / "ooosplat").exists()
