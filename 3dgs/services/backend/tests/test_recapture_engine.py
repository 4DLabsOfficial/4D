"""The original and Reshoot v2 CLIs must reach the same unmodified engine."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def engine(monkeypatch):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "recapture_engine", scripts / "ooosplat_engine.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "tail", [[], ["--alpha-mode", "transparent"], ["--alpha-mode=transparent"]]
)
def test_native_positional_input_can_precede_alpha_mode(engine, tmp_path, tail):
    dataset = tmp_path / "dataset with spaces"
    dataset.mkdir()
    args = [
        "--total-train-iters",
        "15000",
        "--export-path",
        str(tmp_path),
        "--export-name",
        "final.ply.tmp",
        str(dataset),
        *tail,
    ]
    saved = args.copy()
    assert engine.brush_dataset(args) == dataset
    assert args == saved  # No rewriting, dropping alpha or changing training.


@pytest.mark.parametrize(
    "args",
    [[], ["--alpha-mode"], ["--alpha-mode="], ["--alpha-mode", "--export-path"], ["-x", "foo"]],
)
def test_ambiguous_or_missing_values_rejected(engine, args):
    with pytest.raises(ValueError):
        engine.brush_dataset(args)


def test_multiple_datasets_and_regular_file_rejected(engine, tmp_path):
    with pytest.raises(ValueError, match="exactly one"):
        engine.brush_dataset([str(tmp_path), str(tmp_path)])
    file = tmp_path / "not-a-directory"
    file.touch()
    with pytest.raises(ValueError, match="directory"):
        engine.brush_dataset([str(file)])


@pytest.mark.parametrize(
    "command,flag",
    [
        ("vocab_tree_matcher", "--VocabTreeMatching.num_threads"),
        ("vocab_tree_retriever", "--num_threads"),
    ],
)
def test_recapture_only_retrieval_limit_preserves_native_candidates(engine, command, flag):
    import recapture_colmap_engine

    args = [
        command,
        "--database_path",
        "/own/db",
        "--num_images",
        "30",
        "--database_image_list_path",
        "/own/registered-old.txt",
        "--query_image_list_path",
        "/own/new.txt",
    ]
    expected = args + [flag, "1"]
    assert recapture_colmap_engine.retrieval_arguments(args) == expected
    assert recapture_colmap_engine.retrieval_arguments(args + [flag, "-1"]) == expected
    assert recapture_colmap_engine.retrieval_arguments(args + [flag + "=32"]) == expected
    assert recapture_colmap_engine.retrieval_arguments(expected) == expected


@pytest.mark.parametrize(
    "command",
    ["feature_extractor", "mapper", "matches_importer", "exhaustive_matcher", "sequential_matcher"],
)
def test_recapture_wrapper_never_changes_other_native_algorithms(engine, command):
    import recapture_colmap_engine

    args = [command, "--database_path", "/own/db"]
    assert recapture_colmap_engine.retrieval_arguments(args) == args


def test_recapture_gpu_ba_is_explicit_pinned_single_gpu_and_mapper_only(engine):
    import recapture_colmap_engine

    enabled = {
        "SPLATCAPTURE_RECAPTURE_GPU_BA": "upstream-060-v1",
        "OOOSPLAT_COLMAP_BACKEND": "ooosplat-060",
        "GPU": "3",
        "CUDA_VISIBLE_DEVICES": "3",
    }
    assert recapture_colmap_engine.use_gpu_ba(["mapper"], enabled)
    assert not recapture_colmap_engine.use_gpu_ba(["mapper"], {})
    for args in [["mapper", "--help"], ["feature_extractor"], ["vocab_tree_matcher"]]:
        assert not recapture_colmap_engine.use_gpu_ba(args, enabled)
    for overrides in [
        {"GPU": "8", "CUDA_VISIBLE_DEVICES": "8"},
        {"CUDA_VISIBLE_DEVICES": "0,1"},
        {"OOOSPLAT_COLMAP_BACKEND": "other"},
    ]:
        with pytest.raises(ValueError):
            recapture_colmap_engine.use_gpu_ba(["mapper"], {**enabled, **overrides})


def test_recapture_gpu_ba_forwards_native_database_without_ambient_variable(engine, monkeypatch):
    import ooosplat_060_ba
    import recapture_colmap_engine

    monkeypatch.setenv("SPLATCAPTURE_RECAPTURE_GPU_BA", "upstream-060-v1")
    monkeypatch.setenv("OOOSPLAT_COLMAP_BACKEND", "ooosplat-060")
    monkeypatch.setenv("GPU", "3")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "3")
    monkeypatch.delenv("OOOSPLAT_BA_DATABASE", raising=False)
    args = [
        "mapper",
        "--database_path",
        "/private/job/database.db",
        "--input_path",
        "/private/job/input",
        "--output_path",
        "/private/job/new-model",
    ]
    monkeypatch.setattr(recapture_colmap_engine.sys, "argv", ["colmap", *args])
    monkeypatch.setattr(
        recapture_colmap_engine.ooosplat_engine,
        "colmap_configuration",
        lambda _: {"binary": "/pinned/colmap"},
    )
    monkeypatch.setattr(recapture_colmap_engine.ooosplat_engine, "verify_colmap", lambda v: v)
    calls = []
    monkeypatch.setattr(ooosplat_060_ba, "run", lambda command, **kw: calls.append((command, kw)))
    recapture_colmap_engine.main()
    assert calls == [(["/pinned/colmap", *args], {"database": Path("/private/job/database.db")})]


def test_edit_list_counts_use_actual_decoder_indices_without_touching_video(engine):
    import recapture_ffprobe

    video = dict(
        index=0,
        codec_type="video",
        nb_frames="933",
        nb_read_frames="900",
        width=1920,
        height=1080,
        duration="30.088",
        tags={"rotate": "90"},
    )
    document = dict(
        streams=[video, dict(index=1, codec_type="audio")], format={"duration": "30.088"}
    )
    counts = recapture_ffprobe.decoded_counts(document)
    assert counts == {"0": 900}
    changes = recapture_ffprobe.reconcile(document, counts)
    assert changes == [dict(stream="0", container_frames="933", decoded_frames=900)]
    assert video["nb_frames"] == "900" and video["tags"] == {"rotate": "90"}
    assert video["width"] == 1920 and document["format"]["duration"] == "30.088"
    assert recapture_ffprobe.reconcile(document, counts) == []


@pytest.mark.parametrize("value", ["N/A", "0", "", "-1"])
def test_missing_decoded_inventory_not_replaced_with_a_guessed_count(engine, value):
    import recapture_ffprobe

    with pytest.raises(ValueError, match="inventory"):
        recapture_ffprobe.decoded_counts(
            dict(streams=[dict(index=0, codec_type="video", nb_read_frames=value)])
        )


def test_decoder_inventory_keeps_a_bounded_long_video_deadline(engine):
    import recapture_ffprobe

    assert 1800 <= recapture_ffprobe.FRAME_INVENTORY_TIMEOUT_SECONDS <= 3600


@pytest.mark.parametrize("warm", [True, False])
def test_paired_geometry_keeps_native_parameters_and_exact_warm_cold_seed(engine, tmp_path, warm):
    import recapture_brush_engine

    raw, target = tmp_path / "raw dataset", tmp_path / "paired dataset"
    raw.mkdir()
    target.mkdir()
    if warm:
        (raw / "init.ply").write_bytes(b"trusted original Gaussian seed, unchanged")
    (target / "init.ply").write_bytes(b"stale prior attempt; must not silently initialize cold")
    args = [
        "--total-train-iters",
        "15000",
        "--max-resolution",
        "1920",
        str(raw),
        "--alpha-mode",
        "transparent",
    ]

    def paired(values, environment):
        assert values[-1] == str(raw)
        assert environment["OOOSPLAT_MULTICAMERA_PROFILE"] == "per-image-v1"
        return values[:-1] + [str(target)]

    result = recapture_brush_engine.paired_arguments(args, {}, prepare=paired)
    assert result == [*args[:4], str(target), *args[5:]]
    assert list(target.glob("init.before-*.previous"))
    if warm:
        assert (target / "init.ply").read_bytes() == (raw / "init.ply").read_bytes()
    else:
        assert not (target / "init.ply").exists()
        assert not list(target.rglob("*.ply"))  # Native fallback must not discover the archive.
    assert args[4] == str(raw)  # No mutation of the admitted native arguments.


@pytest.mark.parametrize("flag", ["--help", "--version", "-h"])
def test_paired_entrypoint_allows_native_capability_probes_without_a_dataset(
    engine, monkeypatch, flag
):
    import recapture_brush_engine

    def forbidden(*args, **kwargs):
        pytest.fail("a help/version probe must not prepare training images")

    calls = []
    monkeypatch.setattr(recapture_brush_engine, "paired_arguments", forbidden)
    monkeypatch.setattr(recapture_brush_engine.ooosplat_engine, "main", lambda: calls.append(flag))
    monkeypatch.setattr(recapture_brush_engine.sys, "argv", ["recapture_brush_engine.py", flag])
    recapture_brush_engine.main()
    assert calls == [flag]
    assert recapture_brush_engine.sys.argv[0] == "brush_app"


def test_colmap_shell_launcher_has_correct_dispatch_identity(engine, monkeypatch):
    import recapture_colmap_engine

    calls = []
    monkeypatch.setattr(
        recapture_colmap_engine.sys, "argv", ["recapture_colmap_engine.py", "--version"]
    )
    monkeypatch.setattr(
        recapture_colmap_engine.ooosplat_engine,
        "main",
        lambda: calls.append(recapture_colmap_engine.sys.argv.copy()),
    )
    recapture_colmap_engine.main()
    assert calls == [["colmap", "--version"]]
