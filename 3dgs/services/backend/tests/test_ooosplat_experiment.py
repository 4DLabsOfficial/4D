import fcntl
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from gsplat_service.job_timing import read_job_timings
from gsplat_service.ooosplat_experiment import ExperimentQueue, OOOSplatPreset
from gsplat_service.presets import resolve_preset
from gsplat_service.result_summary import reconstruction_result


@pytest.fixture(autouse=True)
def engine_import_path(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))


def test_production_preset_is_unchanged():
    production = resolve_preset("reconstruction")
    assert production.iterations == 10000
    assert "worldmirror" in production.algorithm
    assert production.requires_checkpoint
    brush = OOOSplatPreset(fps=8, iterations=15000)
    assert "ooobrush10" in brush.algorithm
    assert "worldmirror" not in brush.algorithm
    assert not brush.requires_checkpoint


def test_fifo_durable_idempotent_queue(tmp_path):
    queue = ExperimentQueue(tmp_path / "queue")
    first, second = "a" * 32, "b" * 32
    queue.enqueue(first)
    queue.enqueue(second)
    queue.enqueue(first)
    assert [row["job_id"] for row in ExperimentQueue(tmp_path / "queue").pending()] == [
        first,
        second,
    ]
    with closing(sqlite3.connect(queue.database)) as db:
        assert db.execute("SELECT COUNT(*) FROM stage_runs").fetchone()[0] == 2
    with pytest.raises(ValueError):
        queue.enqueue("../bad-job")


def test_waiting_is_not_counted_as_processing(tmp_path):
    queue = ExperimentQueue(tmp_path / "queue")
    job_id = "a" * 32
    queue.enqueue(job_id)
    job = SimpleNamespace(
        id=job_id, created_at=datetime.fromtimestamp(100, timezone.utc), completed_at=None
    )
    timing = read_job_timings(queue.database, [job], now=300)[job_id]
    assert timing.processing_seconds == 0
    assert timing.waiting_seconds == 200
    with closing(sqlite3.connect(queue.database)) as db:
        db.execute("UPDATE stage_runs SET status='running', started=250 WHERE job_id=?", (job_id,))
        db.commit()
    timing = read_job_timings(queue.database, [job], now=300)[job_id]
    assert timing.processing_seconds == 50
    assert timing.waiting_seconds == 150


def test_cli_compiles_original_core_without_tauri():
    repo = Path(__file__).resolve().parents[3]
    cargo = (repo / "tools/ooosplat-headless/Cargo.toml").read_text()
    lib = (repo / "tools/ooosplat-headless/src/lib.rs").read_text()
    assert "tauri = " not in cargo
    assert 'path = "../../third_party/ooosplat/src-tauri/src/bin/splatstudio.rs"' in cargo
    for module in ("planner", "presets", "reconstruction"):
        assert f"src/{module}/mod.rs" in lib
    assert '/video-quality-pipeline.rs' in lib
    assert 'pub mod video_quality' in lib
    assert '/multicamera-video.rs' in lib
    build = (repo / "tools/ooosplat-headless/build.rs").read_text()
    assert 'root.join("video/mod.rs")' in build
    assert 'OOOSPLAT_MULTICAMERA_PROFILE' in build
    assert '#[path = "engines.rs"]' in lib
    engines = (repo / "tools/ooosplat-headless/src/engines.rs").read_text()
    for module in ("brush", "ffmpeg", "ffprobe"):
        assert f"src/engines/{module}.rs" in engines
    assert '/multicamera-colmap.rs' in engines
    assert 'root.join("engines/colmap.rs")' in build


def test_engine_wrapper_refuses_forbidden_gpus():
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "scripts/ooosplat_engine.py"
    spec = importlib.util.spec_from_file_location("ooosplat_engine", path)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    for gpu in (-1, 8):
        with pytest.raises(ValueError):
            engine.engine_environment(gpu)
    for gpu in (6, 7):
        assert engine.engine_environment(gpu)["CUDA_VISIBLE_DEVICES"] == str(gpu)


def test_brush_metrics_are_not_mislabelled_held_out():
    result = reconstruction_result(
        {
            "algorithm": "ooosplat-original-brush",
            "worldmirror_initialization_used": False,
            "validation_is_held_out": False,
            "validation": {"psnr": 30.1, "ssim": 0.95},
            "registered_images": 90,
            "worldmirror_frames": 0,
            "additional_real_frames": 90,
        }
    )
    assert result.validation_scope == "fitted_training_views"
    assert result.algorithm_path == "sfm_only"
    assert result.input_images == 90


def test_readiness_checks_actual_worker_lease_not_redis(tmp_path):
    queue = ExperimentQueue(tmp_path / "queue")
    with (tmp_path / "worker.lock").open("a") as owner:
        with pytest.raises(RuntimeError):
            queue.check_worker()
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        queue.check_worker()
    with pytest.raises(RuntimeError):
        queue.check_worker()


def test_camera_export_loader_is_isolated_from_training(monkeypatch):
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "scripts/ooosplat_pipeline.py"
    monkeypatch.syspath_prepend(str(path.parent))
    spec = importlib.util.spec_from_file_location("ooosplat_pipeline", path)
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    original = {"CUDA_VISIBLE_DEVICES": "4", "LD_LIBRARY_PATH": "/training/lib"}
    exported = pipeline.pycolmap_environment(original)
    assert original["LD_LIBRARY_PATH"] == "/training/lib"
    assert "LD_PRELOAD" not in original
    assert exported["CUDA_VISIBLE_DEVICES"] == "4"
    assert "colmap4-ceres-cudss/prefix/lib" in exported["LD_LIBRARY_PATH"]
    assert exported["LD_PRELOAD"].endswith("colmap4/lib/libcrypto.so.3")


def test_sog_supports_real_api_separate_results_and_output(tmp_path, monkeypatch):
    import importlib.util
    import sys

    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    monkeypatch.delitem(sys.modules, "ooosplat_engine", raising=False)
    spec = importlib.util.spec_from_file_location("sog_path_test", scripts / "ooosplat_sog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    results, output = tmp_path / "results", tmp_path / "output"
    results.mkdir()
    output.mkdir()
    ply = results / "model.ply"
    ply.write_bytes(b"ply\n")
    args, mounts = module.artifact_mounts(["--gpu", "0", str(ply), str(output / "model.sog")])
    assert args[-2:] == [str(ply), str(output / "model.sog")]
    assert mounts == [(results, True), (output, False)]
    _, same = module.artifact_mounts([str(ply), str(results / "model.sog")])
    assert same == [(results, False)]
    with pytest.raises(ValueError):
        module.artifact_mounts([str(ply), str(ply)])


def test_deployment_selects_code_after_private_environment_files():
    repo = Path(__file__).resolve().parents[3]
    for name in ("gsplat-api-ooosplat.conf", "gsplat-ooosplat-worker.service"):
        unit = (repo / "deploy/systemd" / name).read_text()
        assert "ExecStart=/usr/bin/env PYTHONPATH=" in unit
        assert "gsplat-stage5-ooosplat-hq/services/backend/src " in unit


@pytest.mark.parametrize(
    ("command", "flag"),
    [
        ("feature_extractor", "--FeatureExtraction.use_gpu"),
        ("sequential_matcher", "--FeatureMatching.use_gpu"),
        ("exhaustive_matcher", "--SiftMatching.use_gpu"),
    ],
)
@pytest.mark.parametrize("backend", ["conda42", "native-success42"])
def test_colmap_gpu_backend_changes_no_other_algorithm_arguments(
    monkeypatch, command, flag, backend
):
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "scripts/ooosplat_engine.py"
    spec = importlib.util.spec_from_file_location("ooosplat_gpu_test", path)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    monkeypatch.setenv("GPU", "4")
    if backend == "conda42":
        monkeypatch.delenv(engine.BACKEND_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(engine.BACKEND_VARIABLE, backend)
    monkeypatch.setattr(engine, "verify_colmap", lambda config: config)
    index_flag = (
        "--SiftMatching.gpu_index"
        if flag == "--SiftMatching.use_gpu"
        else "--FeatureExtraction.gpu_index"
        if command == "feature_extractor"
        else "--FeatureMatching.gpu_index"
    )
    args = [command, flag, "0", index_flag, "4", "--database_path", "/test/database.db"]
    monkeypatch.setattr(engine.sys, "argv", ["/test/colmap", *args])
    calls = []

    def record(path, arguments, environment):
        calls.append((path, arguments, environment))
        raise RuntimeError("captured, not executed")

    monkeypatch.setattr(engine.os, "execve", record)
    with pytest.raises(RuntimeError, match="captured, not executed"):
        engine.main()
    _, actual, environment = calls[0]
    assert actual[1:] == [
        command,
        flag,
        "1",
        index_flag,
        "0",
        "--database_path",
        "/test/database.db",
    ]
    assert environment["CUDA_VISIBLE_DEVICES"] == "4"
    assert (
        environment["LD_LIBRARY_PATH"]
        == engine.colmap_configuration({engine.BACKEND_VARIABLE: backend})["library_path"]
    )


def test_successful_colmap_build_is_pinned_and_keeps_native_mapper_arguments(monkeypatch):
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "scripts/ooosplat_engine.py"
    spec = importlib.util.spec_from_file_location("ooosplat_native_test", path)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    monkeypatch.setenv("GPU", "2")
    monkeypatch.setenv(engine.BACKEND_VARIABLE, "native-success42")
    monkeypatch.setenv("LD_PRELOAD", "/unrelated/library.so")
    args = [
        "mapper",
        "--database_path",
        "/test/database.db",
        "--image_path",
        "/test/images",
        "--output_path",
        "/test/sparse",
    ]
    monkeypatch.setattr(engine.sys, "argv", ["/test/colmap", *args])
    verified, executed = [], []
    monkeypatch.setattr(engine, "verify_colmap", lambda config: verified.append(config.copy()))

    def record(executable, arguments, environment):
        executed.append((executable, arguments, environment))
        raise RuntimeError("captured, not executed")

    monkeypatch.setattr(engine.os, "execve", record)
    with pytest.raises(RuntimeError, match="captured, not executed"):
        engine.main()
    executable, actual, environment = executed[0]
    assert executable == str(engine.NATIVE_COLMAP)
    assert actual[1:] == args
    assert verified[0]["sha256"] == (
        "31cf33bbc17d03369c3c1378cd9e9ae18a1e27fbaad700c35c1b676cabc56de6"
    )
    assert environment["LD_LIBRARY_PATH"] == engine.NATIVE_LIBRARIES
    assert environment["CUDA_VISIBLE_DEVICES"] == "2"
    assert environment["MKL_NUM_THREADS"] == "1"
    assert "LD_PRELOAD" not in environment


def test_pinned_colmap_hash_rejects_a_replaced_binary(tmp_path, monkeypatch):
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "scripts/ooosplat_engine.py"
    spec = importlib.util.spec_from_file_location("ooosplat_hash_test", path)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    executable = tmp_path / "colmap"
    executable.write_bytes(b"not the retained successful binary")
    configuration = engine.colmap_configuration({engine.BACKEND_VARIABLE: "native-success42"})
    configuration["binary"] = str(executable)
    with pytest.raises(RuntimeError, match="pinned successful recipe"):
        engine.verify_colmap(configuration)
    with pytest.raises(ValueError, match="unknown COLMAP backend"):
        engine.colmap_configuration({engine.BACKEND_VARIABLE: "unverified"})


def test_16bit_alpha_matches_successful_decoder_and_preserves_other_masks(tmp_path, monkeypatch):
    import importlib.util
    import struct
    import zlib

    from PIL import Image

    path = Path(__file__).resolve().parents[3] / "scripts/ooosplat_mask.py"
    spec = importlib.util.spec_from_file_location("ooosplat_alpha_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    images, masks = tmp_path / "frames", tmp_path / "masks"
    images.mkdir()
    masks.mkdir()

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    values = [0, 127, 128, 255, 256, 257, 65534, 65535]
    scanlines = b"".join(
        b"\0" + b"".join(struct.pack(">HHHH", 32768, 32768, 32768, a) for a in values[i : i + 4])
        for i in (0, 4)
    )
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 2, 16, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scanlines))
        + chunk(b"IEND", b"")
    )
    original = images / "frame_000001.png"
    original.write_bytes(png)
    upstream_mask = masks / (original.name + ".png")
    Image.new("L", (4, 2), 255).save(upstream_mask)
    before = upstream_mask.read_bytes()
    Image.new("RGBA", (4, 2), (127, 127, 127, 1)).save(images / "8bit.png")
    Image.new("L", (4, 2), 5).save(masks / "8bit.png.png")
    eight_bit_before = (masks / "8bit.png.png").read_bytes()
    records = module.restore_alpha(images, masks)
    assert len(records) == 1 and records[0]["changed_from_upstream"]
    with Image.open(upstream_mask) as corrected:
        assert list(corrected.getdata()) == [a >> 8 for a in values]
    assert original.read_bytes() == png
    assert (masks / "8bit.png.png").read_bytes() == eight_bit_before
    assert (tmp_path / "upstream-16bit-masks" / upstream_mask.name).read_bytes() == before
    corrected_bytes = upstream_mask.read_bytes()
    assert not module.restore_alpha(images, masks)[0]["changed_from_upstream"]
    assert upstream_mask.read_bytes() == corrected_bytes
