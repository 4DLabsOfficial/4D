import json
from pathlib import Path

import pytest


@pytest.fixture
def presets(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    import ooosplat_060_presets

    return ooosplat_060_presets


def test_no_bridge_changes_only_official_trigger_not_training_or_ba(presets):
    root = Path(__file__).resolve().parents[3]
    config = presets.training_configuration(root)
    original = json.loads(
        (root / "third_party/ooosplat/config/pipeline-optimization.json").read_text()
    )
    expected = json.loads(json.dumps(original))
    expected["shared"]["bridgeTriggerRatio"] = 0.0
    assert config == expected
    assert config["brushProfiles"]["balanced"]["maxSplats"] == 1000000
    assert config["brushProfiles"]["fast"]["maxSplats"] == 500000
    for name, steps in (("fast", 8000), ("balanced", 15000), ("highLarge", 30000)):
        preset = config["brushProfiles"][name]
        assert preset["totalSteps"] == steps
        assert preset["densification"]["growthGradThreshold"] == (
            original["brushProfiles"][name]["densification"]["growthGradThreshold"]
        )
    assert config["brushProfiles"]["balanced"]["densification"]["growthSelectFraction"] == 0.12
    assert config["brushProfiles"]["balanced"]["densification"]["growthStopIter"] == 13000
    for section in ("caspar", "qualities", "highVram"):
        assert config[section] == original[section]
    assert config["shared"]["goodRegistrationRatio"] == original["shared"]["goodRegistrationRatio"]
    assert config["shared"]["brushRefineEvery"] == original["shared"]["brushRefineEvery"]
    assert config["brushProfiles"]["highLarge"]["maxSplats"] == 4000000
    assert config["brushProfiles"]["highLarge"]["oomFallback"] == "highStandard"


@pytest.mark.parametrize("name,cap,fraction,stop,fallback", [
    ("highLow", 1200000, 0.13, 21000, "highEmergency"),
    ("highStandard", 1500000, 0.14, 23000, "highLow"),
    ("highLarge", 4000000, 0.15, 24000, "highStandard"),
    ("highEmergency", 1000000, 0.10, 16000, None),
])
def test_high_profiles_keep_author_budgets_and_bounded_oom_chain(
    presets, name, cap, fraction, stop, fallback
):
    root = Path(__file__).resolve().parents[3]
    profile = presets.training_configuration(root)["brushProfiles"][name]
    assert profile["totalSteps"] == 30000
    assert profile["maxSplats"] == cap
    assert profile["densification"]["growthSelectFraction"] == fraction
    assert profile["densification"]["growthStopIter"] == stop
    assert profile["oomFallback"] == fallback


def test_job_config_uses_official_runtime_hook_without_overwriting(presets, tmp_path):
    root = Path(__file__).resolve().parents[3]
    environment = {}
    result = presets.configure_training(environment, root, tmp_path)
    path = Path(environment[presets.VARIABLE])
    assert path.parent == tmp_path
    assert result["profile"] == presets.PROFILE
    assert result["author_training_presets_restored"] is True
    assert result["new_balanced_one_million_cap_removed"] is False
    assert result["bridge_backfill_policy"] == {
        "profile": presets.BRIDGE_PROFILE, "enabled": False, "trigger_ratio": 0.0,
    }
    assert json.loads(path.read_text()) == presets.training_configuration(root)
    assert json.loads(path.read_text())["brushProfiles"]["balanced"]["maxSplats"] == 1000000
    with pytest.raises(FileExistsError):
        presets.configure_training(environment, root, tmp_path)


def test_new_jobs_cannot_mutate_an_existing_job_snapshot(presets, tmp_path):
    root = Path(__file__).resolve().parents[3]
    old_job, new_job = tmp_path / "old", tmp_path / "new"
    old_job.mkdir()
    new_job.mkdir()
    old_path = old_job / "ooosplat-training-config.json"
    old_path.write_text('{"budget": "previous uncapped experiment"}\n')
    old_contents = old_path.read_bytes()
    original_path = root / "third_party/ooosplat/config/pipeline-optimization.json"
    original_contents = original_path.read_bytes()
    presets.configure_training({}, root, new_job)
    assert old_path.read_bytes() == old_contents
    assert original_path.read_bytes() == original_contents


def test_explicit_five_million_cap_changes_only_balanced_cap(presets, tmp_path):
    root = Path(__file__).resolve().parents[3]
    original = presets.training_configuration(root)
    environment = {presets.CAP_VARIABLE: "5000000"}
    result = presets.configure_training(environment, root, tmp_path)
    changed = json.loads(Path(environment[presets.VARIABLE]).read_text())
    assert changed["brushProfiles"]["balanced"]["maxSplats"] == 5000000
    changed["brushProfiles"]["balanced"]["maxSplats"] = 1000000
    assert changed == original
    assert presets.training_configuration(root) == original
    assert result["profile"] == presets.CAP_PROFILE
    assert result["explicit_balanced_cap_override"] is True
    assert result["author_training_presets_restored"] is False


@pytest.mark.parametrize("cap", ["", "0", "-1", "5e6", "abc", "4294967296", "５００００００"])
def test_invalid_cap_rejected_before_snapshot(presets, tmp_path, cap):
    root = Path(__file__).resolve().parents[3]
    with pytest.raises(ValueError):
        presets.configure_training({presets.CAP_VARIABLE: cap}, root, tmp_path)
    assert not (tmp_path / "ooosplat-training-config.json").exists()


def test_native_no_bridge_result_must_preserve_initial_count(presets):
    result = presets.validate_no_bridge_result(
        {"inputImages": 1200}, {"bridgeBackfill": {"status": "notNeeded", "plan": None}}, 1200,
    )
    assert result["added_images"] == 0 and result["final_input_images"] == 1200


@pytest.mark.parametrize("state", [
    {}, {"bridgeBackfill": None},
    *({"bridgeBackfill": {"status": value}} for value in (
        "running", "completed", "failedRolledBack", "notEvaluated", "noBudget",
    )),
])
def test_native_unexpected_bridge_state_is_not_published(presets, state):
    with pytest.raises(RuntimeError, match="native Bridge"):
        presets.validate_no_bridge_result({"inputImages": 1200}, state, 1200)


@pytest.mark.parametrize("count,plan", [
    (2000, None), (1199, None), (1200, {"selectedFrameIndices": [1]}),
])
def test_native_frame_addition_or_replacement_is_not_published(presets, count, plan):
    with pytest.raises(RuntimeError, match="input frames changed"):
        presets.validate_no_bridge_result(
            {"inputImages": count}, {"bridgeBackfill": {"status": "notNeeded", "plan": plan}}, 1200,
        )
