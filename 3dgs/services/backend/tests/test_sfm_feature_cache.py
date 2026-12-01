from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def cache():
    path = Path(__file__).resolve().parents[3] / "scripts/sfm_feature_cache.py"
    spec = importlib.util.spec_from_file_location("sfm_feature_cache_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Options:
    def __init__(self, **values):
        self.values = values

    def todict(self):
        return dict(self.values)


def test_feature_receipt_checks_pixels_inventory_options_and_version(cache, tmp_path):
    names = ["frame_00000000.jpg", "frame_00000001.jpg"]
    for name in names:
        (tmp_path / name).write_bytes(b"fixture")
    options = Options(gpu_index="0,1", num_threads=4, sift={"max_num_features": 8192})
    receipt = tmp_path / "receipt.json"
    cache.record_features(receipt, tmp_path, names, options, "4.2.0")
    payload = json.loads(receipt.read_text())
    moved = Options(gpu_index="2,3", num_threads=8, sift={"max_num_features": 8192})
    assert cache.validate_receipt(payload, tmp_path, names, moved, "4.2.0") is None
    assert (
        cache.validate_receipt(payload, tmp_path, names[::-1], moved, "4.2.0")
        == "image_inventory_changed"
    )
    assert (
        cache.validate_receipt(payload, tmp_path, names, moved, "4.1.0")
        == "incompatible_cache_version"
    )
    assert cache.validate_receipt([], tmp_path, names, moved, "4.2.0") == "invalid_feature_receipt"
    changed = Options(sift={"max_num_features": 4096})
    assert (
        cache.validate_receipt(payload, tmp_path, names, changed, "4.2.0")
        == "feature_options_changed"
    )
    (tmp_path / names[0]).write_bytes(b"new-pixels")
    assert (
        cache.validate_receipt(payload, tmp_path, names, moved, "4.2.0") == "prepared_image_changed"
    )


def test_match_contract_requires_same_pairing_and_vocabulary(cache, tmp_path):
    vocab = tmp_path / "vocab.bin"
    vocab.write_bytes(b"vocabulary")
    match = Options(gpu_index="0", num_threads=8, sift={"max_ratio": 0.8})
    pairing = Options(overlap=30, quadratic_overlap=True, num_threads=8, vocab_tree_path="old/path")
    first = cache.matching_contract(
        match, method="sequential-loop", pairing=pairing, vocab_tree=vocab
    )
    pairing.values.update(num_threads=16, vocab_tree_path="new/path")
    assert first == cache.matching_contract(
        match, method="sequential-loop", pairing=pairing, vocab_tree=vocab
    )
    pairing.values["overlap"] = 10
    assert first != cache.matching_contract(
        match, method="sequential-loop", pairing=pairing, vocab_tree=vocab
    )
    pairing.values["overlap"] = 30
    vocab.write_bytes(b"different-vocabulary")
    assert first != cache.matching_contract(
        match, method="sequential-loop", pairing=pairing, vocab_tree=vocab
    )


def test_completed_matching_is_explicit_atomic_receipt(cache, tmp_path):
    name = "frame_00000000.jpg"
    (tmp_path / name).write_bytes(b"image")
    receipt = tmp_path / "receipt.json"
    cache.record_features(receipt, tmp_path, [name], Options(use_gpu=True), "4.2.0")
    assert json.loads(receipt.read_text())["matching_complete"] is False
    cache.record_matching(receipt, {"method": "sequential-loop"})
    assert json.loads(receipt.read_text())["matching_complete"] is True
    assert not receipt.with_suffix(".json.tmp").exists()


@pytest.mark.parametrize("mode", ["absent", "malformed", "changed"])
def test_cache_miss_does_not_create_database(cache, tmp_path, mode):
    source, destination, receipt = (tmp_path / n for n in ("old.db", "new.db", "receipt.json"))
    source.touch()
    if mode == "malformed":
        receipt.write_text("not-json")
    elif mode == "changed":
        receipt.write_text(json.dumps({"schema_version": 0, "images": {}}))

    class Pycolmap:
        __version__ = "4.2.0"

    result = cache.reuse_database(
        Pycolmap,
        source=source,
        receipt_path=receipt,
        destination=destination,
        image_path=tmp_path,
        names=["frame_00000000.jpg"],
        camera_model="OPENCV",
        extraction_options=Options(),
        contract={},
        pairs_path=tmp_path / "pairs.txt",
    )
    assert not result["reused"] and not destination.exists()


def test_existing_database_never_overwritten(cache, tmp_path):
    destination = tmp_path / "existing.db"
    destination.write_bytes(b"keep")
    with pytest.raises(ValueError, match="refusing to overwrite"):
        cache.reuse_database(
            None,
            source=tmp_path / "old.db",
            receipt_path=tmp_path / "receipt.json",
            destination=destination,
            image_path=tmp_path,
            names=[],
            camera_model="OPENCV",
            extraction_options=Options(),
            contract={},
            pairs_path=tmp_path / "pairs.txt",
        )
    assert destination.read_bytes() == b"keep"
