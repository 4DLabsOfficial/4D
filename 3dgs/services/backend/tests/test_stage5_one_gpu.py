"""Stage5 changes only the WorldMirror resource allocation."""

from pathlib import Path

import pytest

from gsplat_service.config import Settings
from gsplat_service.models import Job, Upload
from gsplat_service.stage4_plan import command_for, create_plan, plan_path
from gsplat_service.stage4_policy import STAGE5_GPU_POOLS
from gsplat_service.stage4_scheduler import SCENE_STAGES, STAGE5_STAGES, SchedulerStore


def finish(store, claim):
    assert store.finish(claim["job_id"], claim["stage"], claim["token"],
                        process_exited=True, output_manifest={"verified": True})


def test_stage5_keeps_sfm_and_four_card_training(tmp_path: Path):
    assert [stage.name for stage in STAGE5_STAGES] == [stage.name for stage in SCENE_STAGES]
    assert STAGE5_STAGES[1].name == "worldmirror"
    assert STAGE5_STAGES[1].gpu_count == 1
    assert STAGE5_GPU_POOLS["worldmirror"] == ("4", "5")
    assert STAGE5_GPU_POOLS["gsplat"] == ("0", "1", "2", "3")
    assert STAGE5_STAGES[5].name == "training"
    assert STAGE5_STAGES[5].gpu_count == 4
    store = SchedulerStore(tmp_path / "queue.db", STAGE5_GPU_POOLS)
    store.submit("old", stages=STAGE5_STAGES)
    prepare = store.claim()
    assert prepare["stage"] == "prepare"
    finish(store, prepare)
    wm = store.claim()
    assert wm["stage"] == "worldmirror" and wm["gpus"] == ["4"]
    features = store.claim()
    assert features["stage"] == "features" and features["gpus"] == ["5"]
    finish(store, wm)
    finish(store, features)
    matching = store.claim()
    assert matching["stage"] == "matching" and matching["gpus"] == ["4", "5"]


def test_stage5_worldmirror_borrows_gpu5_while_older_mapping_owns_gpu4(tmp_path):
    store = SchedulerStore(tmp_path / "queue.db", STAGE5_GPU_POOLS)
    store.submit("old", stages=STAGE5_STAGES)
    finish(store, store.claim())  # prepare
    wm, features = store.claim(), store.claim()
    finish(store, wm)
    finish(store, features)
    finish(store, store.claim())  # matching
    mapping = store.claim()
    assert mapping["stage"] == "mapping" and mapping["gpus"] == ["4"]

    store.submit("young", stages=STAGE5_STAGES)
    finish(store, store.claim())  # prepare
    borrowed = store.claim()
    assert borrowed["job_id"] == "young"
    assert borrowed["stage"] == "worldmirror" and borrowed["gpus"] == ["5"]
    assert store.claim() is None  # never overcommit either upstream GPU
    finish(store, mapping)
    training = store.claim()
    assert training["job_id"] == "old" and training["stage"] == "training"
    assert training["gpus"] == ["0", "1", "2", "3"]
    assert {row["gpu"] for row in store.snapshot()["leases"]} == set("01235")


def test_stage5_can_start_on_gpu5_but_never_uses_excluded_cards(tmp_path):
    store = SchedulerStore(tmp_path / "queue.db", STAGE5_GPU_POOLS)
    store.submit("one", stages=STAGE5_STAGES)
    finish(store, store.claim())
    wm = store.claim(unavailable={"4"})
    assert wm["stage"] == "worldmirror" and wm["gpus"] == ["5"]
    assert not ({"6", "7"} & {row["gpu"] for row in store.snapshot()["leases"]})


@pytest.mark.parametrize("variant,gpus,default", [
    ("stage5", ["4"], "4"),
    ("stage5", ["5"], "4"),
    ("stage4", ["4", "5"], "4,5"),
])
def test_worldmirror_command_uses_actual_lease_without_changing_plan(
    tmp_path, variant, gpus, default,
):
    script = tmp_path / "scripts/run_scene_hybrid_experiment.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/bash\nexit 0\n")
    settings = Settings(data_root=tmp_path / "data", reconstruction_variant=variant,
                        worldmirror_pipeline_script=script)
    job = Job(id="a" * 32, upload_id="b" * 32, owner="test", orientation="auto")
    upload = Upload(id="b" * 32, owner="test", filename="clip.mp4", extension=".mp4",
                    content_type="video/mp4", size_bytes=1, storage_path=str(tmp_path / "clip"))
    plan = create_plan(settings, job, upload)
    receipt = plan_path(settings, job.id)
    original = receipt.read_bytes()
    assert plan["environment"]["WORLDMIRROR_GPUS"] == default
    claim = {"job_id": job.id, "stage": "worldmirror", "gpus": gpus}
    command = command_for(settings, claim)
    assert command.env["WORLDMIRROR_GPUS"] == ",".join(gpus)
    assert command.env["WORLDMIRROR_MAX_FRAMES"] == ("32" if variant == "stage5" else "64")
    assert command.env["GSPLAT_BATCH_SIZE"] == "2"
    assert command.env["EFFECTIVE_TRAINING_STEPS"] == "10000"
    assert receipt.read_bytes() == original
    training = command_for(settings, claim | {"stage": "training", "gpus": list("0123")})
    assert training.env["WORLDMIRROR_GPUS"] == default  # no shared-dict mutation
    assert training.env["GPUS"] == "0,1,2,3"
    for invalid in ([], ["6"], ["7"], ["4", "4"], ["4", "5", "6"]):
        with pytest.raises(ValueError, match="invalid WorldMirror GPU lease"):
            command_for(settings, claim | {"gpus": invalid})
