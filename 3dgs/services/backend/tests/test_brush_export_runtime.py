import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


def test_export_override_is_explicit_and_hash_pinned(tmp_path, monkeypatch):
    script = Path(__file__).parents[3] / "scripts/ooosplat_brush_export.py"
    spec = importlib.util.spec_from_file_location("brush_export_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "RUNTIME_ROOT", tmp_path)
    assert module.configuration({}) is None
    binary = tmp_path / "brush-cli"
    binary.write_bytes(b"fixture not executable")
    patch = script.parents[1] / "patches/ooobrush-bounded-export.patch"
    receipt = {
        "profile": module.PROFILE,
        "upstream_commit": module.UPSTREAM,
        "patch_sha256": hashlib.sha256(patch.read_bytes()).hexdigest(),
        "training_algorithm_changed": False,
        "export_chunk_splats": 65536,
        "binary": str(binary),
        "sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
    }
    manifest = tmp_path / "runtime.json"
    manifest.write_text(json.dumps(receipt))
    env = {
        "OOOSPLAT_BRUSH_EXPORT_PROFILE": module.PROFILE,
        "OOOSPLAT_COLMAP_BACKEND": "ooosplat-060",
        "OOOSPLAT_BRUSH_EXPORT_MANIFEST": str(manifest),
        "OOOSPLAT_BRUSH_EXPORT_MANIFEST_SHA256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
    }
    assert module.configuration(env)["binary"] == str(binary)
    binary.write_bytes(b"changed")
    with pytest.raises(ValueError, match="executable"):
        module.configuration(env)
    binary.write_bytes(b"fixture not executable")
    receipt["training_algorithm_changed"] = True
    manifest.write_text(json.dumps(receipt))
    env["OOOSPLAT_BRUSH_EXPORT_MANIFEST_SHA256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="provenance"):
        module.configuration(env)


def test_only_one_final_export_oom_can_retry(monkeypatch):
    scripts = Path(__file__).parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    from ooosplat_brush_export import retry_final_export

    args = ["--total-train-iters", "15000", "--max-splats", "1000000", "dataset"]
    tail = "Export started: iteration 15000, final.ply.tmp\nwgpu error: Out of Memory"
    assert retry_final_export(1, tail, args, 0)
    assert not retry_final_export(1, tail, args, 1)
    assert not retry_final_export(0, tail, args, 0)
    assert not retry_final_export(-15, tail, args, 0)
    assert not retry_final_export(1, "Out of Memory at training step 500", args, 0)
    assert not retry_final_export(1, "Export failed: disk full", args, 0)


def test_capture_preserves_logs_and_child_identity(tmp_path, monkeypatch, capsys):
    import os
    import sys

    scripts = Path(__file__).parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    from ooosplat_brush_export import capture_process

    children = []
    code, tail = capture_process(
        [
            sys.executable,
            "-c",
            "import sys;print('iteration 15000');print('wgpu error: Out of Memory',file=sys.stderr);sys.exit(1)",
        ],
        os.environ.copy(),
        children.append,
    )
    assert code == 1 and len(children) == 1 and children[0].poll() == 1
    assert "iteration 15000" in tail and "Out of Memory" in tail
    captured = capsys.readouterr()
    assert "iteration 15000" in captured.out and "Out of Memory" in captured.err
