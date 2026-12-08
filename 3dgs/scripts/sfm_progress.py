"""Declare the denominator and range for real COLMAP log counters."""
from __future__ import annotations

import json


def sfm_phase(phase, label, start, end, total=0, registered_base=0):
    print("@@GSPLAT_SFM_PHASE\t" + json.dumps({
        "phase": phase, "label": label, "start": start, "end": end,
        "total": total, "registered_base": registered_base,
    }, ensure_ascii=False), flush=True)
