"""Operator release tooling pins the new native binary and its resource pack."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest


def script(name):
    path = Path(__file__).resolve().parents[3] / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_driver_hash_and_gpu_boundaries_are_verified(tmp_path):
    module = script("deploy_recapture_release.py")
    driver = tmp_path / "native-fixture"
    driver.write_bytes(b"explicit test fixture, not native reconstruction")
    receipt = dict(
        upstream="82d46203635dfb338f8fa5118c9c09bd66f905ec",
        gpus=list(range(6)),
        native_sha256=hashlib.sha256(driver.read_bytes()).hexdigest(),
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(receipt))
    assert module.validated_driver(driver) == (driver, receipt["native_sha256"])
    driver.write_bytes(b"drifted executable fixture")
    with pytest.raises(ValueError, match="verified installation manifest"):
        module.validated_driver(driver)
    receipt["native_sha256"] = hashlib.sha256(driver.read_bytes()).hexdigest()
    receipt["gpus"] = list(range(8))
    manifest.write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match="verified installation manifest"):
        module.validated_driver(driver)


def test_installer_includes_hash_verified_vocabulary_before_manifest(tmp_path, monkeypatch):
    module = script("install_recapture_runtime.py")
    repo = tmp_path / "repo"
    repo.mkdir()
    driver = tmp_path / "native-fixture"
    driver.write_bytes(b"not an algorithm execution")
    vocabulary = tmp_path / "vocab-fixture.bin"
    vocabulary.write_bytes(b"pinned fixture")
    destination = tmp_path / "new-runtime"
    calls = []

    def install(source, engines, file):
        assert (engines / "linux/colmap/bin/colmap").is_file()
        calls.append((source, engines, file))
        return {"sha256": hashlib.sha256(file.read_bytes()).hexdigest()}

    monkeypatch.setattr(module, "install_vocabulary", install)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "install",
            "--repo",
            str(repo),
            "--driver",
            str(driver),
            "--destination",
            str(destination),
            "--vocabulary-source",
            str(vocabulary),
        ],
    )
    module.main()
    receipt = json.loads((destination / "manifest.json").read_text())
    assert calls == [(repo, destination / "engines", vocabulary)]
    assert receipt["vocabulary"]["sha256"] == hashlib.sha256(vocabulary.read_bytes()).hexdigest()
    assert receipt["native_sha256"] == hashlib.sha256(driver.read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        module.main()
