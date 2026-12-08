from pathlib import Path
import sqlite3

import pytest


@pytest.fixture(autouse=True)
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))


@pytest.mark.parametrize("gpu", [6, 7])
def test_recapture_gpu_ba_accepts_the_new_cards_with_same_single_lease(gpu):
    from recapture_colmap_engine import use_gpu_ba
    assert use_gpu_ba(["mapper"], {"SPLATCAPTURE_RECAPTURE_GPU_BA": "upstream-060-v1",
        "OOOSPLAT_COLMAP_BACKEND": "ooosplat-060", "GPU": str(gpu), "CUDA_VISIBLE_DEVICES": str(gpu)})


@pytest.mark.parametrize("gpu", [6, 7])
def test_joint_entry_accepts_new_card_before_input_validation(tmp_path, monkeypatch, gpu):
    import recapture_joint_pipeline as pipeline
    from types import SimpleNamespace
    monkeypatch.setenv("GPU", str(gpu))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", str(gpu))
    monkeypatch.setenv("SPLAT_RECAPTURE_REQUEST", "test fixture, never submitted")
    monkeypatch.setattr(pipeline.sys, "argv", ["recapture", str(tmp_path), str(tmp_path)])
    def captured(value):
        raise RuntimeError("input validation reached without GPU work")
    monkeypatch.setattr(pipeline, "ExternalRecapture", SimpleNamespace(model_validate_json=captured))
    with pytest.raises(RuntimeError, match="input validation reached"):
        pipeline.main()


@pytest.mark.parametrize("gpu", [6, 7])
def test_joint_sfm_accepts_new_card_before_runtime_or_cuda_loading(monkeypatch, gpu):
    import recapture_joint_sfm as joint
    import ooosplat_plain_sfm as plain
    monkeypatch.setenv("GPU", str(gpu))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", str(gpu))
    monkeypatch.setattr(joint.sys, "argv", ["joint", "/private-fixture/request.json"])
    monkeypatch.setattr(joint.sys, "path", list(joint.sys.path))
    monkeypatch.setattr(joint, "load", lambda _: {"project": "/fixture/new", "source_project": "/fixture/old"})
    def captured():
        raise RuntimeError("runtime validation reached without GPU work")
    monkeypatch.setattr(plain, "verify_runtime", captured)
    with pytest.raises(RuntimeError, match="runtime validation reached"):
        joint.main()


def test_candidates_have_no_old_old_or_false_session_boundary():
    from recapture_joint_sfm import propose_pairs
    pairs = propose_pairs(["a", "b", "c"], ["x", "y", "z"], [("b", "y")], {"b": ["a"]}, sequential=True)
    assert pairs == [("a", "y"), ("b", "y"), ("x", "y"), ("x", "z"), ("y", "z")]
    assert ("c", "x") not in pairs


def test_new_photo_pairs_exhaustive_but_video_neighbours_bounded():
    from recapture_joint_sfm import propose_pairs
    new = [f"x{i:03}" for i in range(30)]
    video = propose_pairs(["a"], new, [("a", new[0])], {}, sequential=True)
    photos = propose_pairs(["a"], new, [("a", new[0])], {}, sequential=False)
    assert (new[0], new[-1]) not in video
    assert (new[0], new[-1]) in photos
    assert len(photos) == 436


@pytest.mark.parametrize("retrieved", [[], [("unknown", "x")], [("a", "unknown")]])
def test_invalid_retrieval_not_accepted_as_a_map_link(retrieved):
    from recapture_joint_sfm import propose_pairs
    with pytest.raises(ValueError):
        propose_pairs(["a"], ["x", "y"], retrieved, {}, sequential=True)


def test_old_and_new_names_cannot_collide():
    from recapture_joint_sfm import propose_pairs
    with pytest.raises(ValueError):
        propose_pairs(["a"], ["a", "b"], [("a", "b")], {}, sequential=True)


def test_standard_budget_comes_from_author_not_old_ply(tmp_path):
    import json
    from recapture_joint_sfm import brush_arguments
    repo = Path(__file__).resolve().parents[3]
    config = json.loads((repo / "third_party/ooosplat/config/pipeline-optimization.json").read_text())
    argv = brush_arguments(config, tmp_path / "dataset", tmp_path / "export")
    assert argv[argv.index("--total-train-iters") + 1] == "15000"
    assert argv[argv.index("--max-splats") + 1] == "1000000"
    assert argv[argv.index("--max-resolution") + 1] == "1920"
    assert argv[argv.index("--growth-stop-iter") + 1] == "13000"
    assert "init.ply" not in " ".join(argv)
    large = brush_arguments(config, tmp_path, tmp_path, initial_points=1200000)
    assert large[large.index("--max-splats") + 1] == "1200000"
    config["brushProfiles"]["balanced"]["maxSplats"] = 4000000
    with pytest.raises(ValueError):
        brush_arguments(config, tmp_path, tmp_path)


def test_snapshot_reads_committed_wal_without_writing_source(tmp_path):
    from recapture_joint_sfm import snapshot_database
    original = tmp_path / "source.db"
    owner = sqlite3.connect(original)
    try:
        owner.execute("PRAGMA journal_mode=WAL")
        owner.execute("CREATE TABLE x(value)")
        owner.execute("INSERT INTO x VALUES (42)"); owner.commit()
        files = [p for p in tmp_path.glob("source.db*")]
        before = {p.name: p.read_bytes() for p in files}
        target = tmp_path / "new.db"
        snapshot_database(original, target)
        assert {p.name: p.read_bytes() for p in files} == before
        with sqlite3.connect(target) as copy:
            assert copy.execute("SELECT value FROM x").fetchone() == (42,)
    finally:
        owner.close()


def test_timestamps_keep_separate_real_capture_timelines(tmp_path):
    from recapture_joint_pipeline import timeline
    base = {"duration": 10, "views": [{"name": "a", "timestamp": 3}], "frame_timestamps": {"b": 8}}
    photos = [tmp_path / "a.jpg", tmp_path / "b.png"]
    times, duration = timeline(base, tmp_path, photos, None)
    assert times == {"a": 3., "b": 8., "recapture_000000.jpg": 10., "recapture_000001.png": 10.5}
    assert duration == 11
    selection = {"images": [{"filename": "a.jpg", "nominal_timestamp_seconds": .2},
                            {"filename": "b.png", "nominal_timestamp_seconds": 2.5}],
                 "original_probe": {"duration": 4.}}
    times, duration = timeline(base, tmp_path, photos, selection)
    assert times["recapture_000001.png"] == 12.5 and duration == 14


def test_symlink_or_traversal_input_is_not_followed(tmp_path):
    from recapture_joint_sfm import checked_file
    root = tmp_path / "root"; root.mkdir()
    outside = tmp_path / "private"; outside.write_bytes(b"private")
    (root / "link.jpg").symlink_to(outside)
    for name in ["../private", "link.jpg"]:
        with pytest.raises(ValueError):
            checked_file(root, name)


def test_app_has_no_capture_condition_or_start_mode_selector():
    repo = Path(__file__).resolve().parents[3]
    source = (repo / "apps/mobile/src/App.tsx").read_text()
    assert '\u8865\u62cd\u8bbe\u7f6e\uff08\u53ef\u9009\uff09' not in source
    assert 'setCondition' not in source and 'setSameCamera' not in source


def test_geometry_source_and_trainer_are_not_legacy_reshoot():
    repo = Path(__file__).resolve().parents[3]
    source = (repo / "scripts/recapture_joint_sfm.py").read_text()
    assert 'seed_feature_identity(registered(old_model)' in source
    assert 'source_final_ply' not in source
    assert 'db.update_camera(camera)' in source
    assert 'command_options(binary, database, feature_images, seed, output)' in source
    assert '"new_lightglue_matching"' in source
    assert '"Mapper.fix_existing_frames", "1"' not in source


def test_joint_children_do_not_inherit_ordinary_main_map_dispatch():
    repo = Path(__file__).resolve().parents[3]
    source = (repo / "scripts/recapture_joint_pipeline.py").read_text()
    assert '"OOOSPLAT_PLAIN_SFM_PROFILE", "OOOSPLAT_PLAIN_INPUT_KIND"' in source
    assert '"OOOSPLAT_MAIN_MAP_MATCHING_PROFILE"' in source


def test_real_brush_iteration_progress_not_estimated_time():
    from recapture_joint_sfm import training_progress
    assert training_progress("[INFO brush_cli] Training progress: iteration=7500 total=15000 elapsed_secs=231.0") == (7500, 50.)
    assert training_progress("Export started: iteration 15000") is None
    assert training_progress("Waiting 120 seconds") is None
    with pytest.raises(ValueError):
        training_progress("Training progress: iteration=2000 total=30000")
