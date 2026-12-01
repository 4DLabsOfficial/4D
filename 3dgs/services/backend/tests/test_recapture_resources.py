import ast
import hashlib
import json
from pathlib import Path

import pytest

from gsplat_service.recapture_resources import (
    VOCABULARY_PATH,
    install_vocabulary,
    resource_spec,
    verify_vocabulary,
)


@pytest.fixture
def pack(tmp_path):
    repo, engines = tmp_path / "repo", tmp_path / "engines"
    launcher = engines / "linux/colmap/bin/colmap"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("test launcher")
    payload = b"fixture offline vocabulary bytes"
    identity = dict(
        path=VOCABULARY_PATH, bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest()
    )
    lock = repo / "third_party/ooosplat-recapture/engines/colmap-runtime.json"
    lock.parent.mkdir(parents=True)
    lock.write_text(json.dumps({"offlineVocabulary": identity}))
    original = tmp_path / "verified-source.bin"
    original.write_bytes(payload)
    return repo, engines, original, lock


def test_missing_fails_before_processing_and_atomic_install_is_idempotent(pack):
    repo, engines, original, _ = pack
    with pytest.raises(ValueError, match="frame selection has not started"):
        verify_vocabulary(repo, engines)
    before = original.read_bytes()
    result = install_vocabulary(repo, engines, original)
    assert result["installed"] and Path(result["path"]).read_bytes() == before
    assert verify_vocabulary(repo, engines)["sha256"] == hashlib.sha256(before).hexdigest()
    inode = Path(result["path"]).stat().st_ino
    assert not install_vocabulary(repo, engines, original)["installed"]
    assert Path(result["path"]).stat().st_ino == inode
    assert original.read_bytes() == before
    assert not list(Path(result["path"]).parent.glob(".vocabulary-*"))


@pytest.mark.parametrize("content", [b"short", b"x" * 32])
def test_corrupt_source_cannot_publish_a_resource(pack, content):
    repo, engines, original, _ = pack
    original.write_bytes(content)
    with pytest.raises(ValueError):
        install_vocabulary(repo, engines, original)
    assert not resource_spec(repo, engines)[0].exists()


def test_existing_same_size_corrupt_file_is_not_overwritten(pack):
    repo, engines, original, _ = pack
    target, _ = resource_spec(repo, engines)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x" * original.stat().st_size)
    before = target.read_bytes()
    with pytest.raises(ValueError, match="SHA-256"):
        install_vocabulary(repo, engines, original)
    assert target.read_bytes() == before


@pytest.mark.parametrize("path", ["/tmp/model.bin", "../../escape.bin", "lib/other.bin"])
def test_runtime_lock_cannot_escape_or_substitute_resources(pack, path):
    repo, engines, _, lock = pack
    body = json.loads(lock.read_text())
    body["offlineVocabulary"]["path"] = path
    lock.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="identity"):
        resource_spec(repo, engines)


def test_external_symlink_rejected(pack, tmp_path):
    repo, engines, original, _ = pack
    target, _ = resource_spec(repo, engines)
    target.parent.mkdir(parents=True)
    target.symlink_to(original)
    with pytest.raises(ValueError, match="regular file"):
        verify_vocabulary(repo, engines)


def test_pipeline_checks_resources_before_frame_selection():
    script = (Path(__file__).resolve().parents[3] / "scripts/recapture_joint_pipeline.py").read_text()
    tree = ast.parse(script)
    verification = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "verify_vocabulary"
    ]
    selection = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and node.value == "scripts/recapture_best_n.py"
    ]
    assert len(verification) == len(selection) == 1
    assert verification[0] < selection[0]
