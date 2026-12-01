from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_module():
    path = REPO_ROOT / "scripts/prepare_worldmirror_fallback_chunks.py"
    spec = importlib.util.spec_from_file_location("worldmirror_fallback", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_overlapping_failed_primary_chunks_are_retried_once() -> None:
    module = _load_module()

    intervals = module._merge_intervals([(0, 16), (9, 25)])
    starts = module._window_starts(0, 25, 25, 8, 4)

    assert intervals == [(0, 25)]
    assert starts == [0, 4, 8, 12, 16, 17]


def test_tail_failure_uses_only_short_tail_windows() -> None:
    module = _load_module()

    intervals = module._merge_intervals([(72, 88), (73, 89)])
    starts = module._window_starts(72, 89, 89, 8, 4)

    assert intervals == [(72, 89)]
    assert starts == [72, 76, 80, 81]


def test_complete_sequence_candidates_cover_both_ends() -> None:
    module = _load_module()

    starts = module._window_starts(0, 81, 81, 8, 4)

    assert starts[0] == 0
    assert starts[-1] == 73
    assert all(
        second - first <= 4
        for first, second in zip(starts, starts[1:], strict=False)
    )
