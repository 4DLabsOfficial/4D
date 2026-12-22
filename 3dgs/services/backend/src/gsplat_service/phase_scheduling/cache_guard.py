"""Reject any disabled stage, persisted compatibility cache or unmeasured cohort."""

import json

FORBIDDEN = frozenset({"recapture_cache", "recapture_anchor_matching"})


def verify_no_cache(folder):
    summary = json.loads((folder / "summary.json").read_bytes())
    if "recapture_cache_compatibility" in summary:
        raise RuntimeError("Unexpected cache export")
    (receipt,) = (folder / "ooosplat").glob("*/work/colmap/splatcapture-plain-sfm/receipt.json")
    info = json.loads(receipt.read_bytes())
    forbidden = {
        "cache_feature_family",
        "recapture_cache",
        "recapture_anchor_links",
        "cache_activated",
    }
    if info.get("status") != "complete" or info.get("training_feature_family") != "superpoint":
        raise RuntimeError("Expected completed learned model")
    if forbidden.intersection(info) or any(
        k.startswith("recapture") for k in info["phase_seconds"]
    ):
        raise RuntimeError("Unexpected recapture receipt")
    if any(
        p.name.startswith(("recapture", "training-sparse", "original-native-sift"))
        for p in receipt.parent.iterdir()
    ):
        raise RuntimeError("Unexpected cache file")


def check_telemetry(out, samples, errors):
    if samples < 2 or errors:
        raise RuntimeError("Invalid host sampling")
    last = None
    for i, line in enumerate((out / "resources.jsonl").open(), 1):
        last = json.loads(line)
        if last["sample_errors"] or not last["io_rates"] or last["without_file_cache_mib"] is None:
            raise RuntimeError("Missing RAM or IO accounting")
    if not last or i != samples or not any(dev["wbytes"] for dev in last["io_devices"].values()):
        raise RuntimeError("Missing disk writes")
