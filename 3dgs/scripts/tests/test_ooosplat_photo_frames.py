from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import ooosplat_photo_frames as photos
import ooosplat_sharp_frames as sharp


@pytest.fixture(scope="module")
def methods():
    return sharp.load_upstream()[1]


@pytest.mark.parametrize("count,expected,buffer", [(20, 20, 0), (1200, 1200, 0),
    (1201, 1200, 0), (3000, 1200, 1), (5000, 1200, 3)])
def test_photo_budget_reuses_the_exact_pinned_best_n(methods, count, expected, buffer):
    scores = [((i + 23) * 37) % 300 for i in range(count)]
    indices, effective_buffer = photos.select_positions(scores, methods)
    records = [{"index": i, "source_index": i, "sharpnessScore": s} for i, s in enumerate(scores)]
    assert effective_buffer == buffer
    assert len(indices) == expected
    assert indices == [r["source_index"] for r in methods.select_best_n_frames_core(records, expected, buffer)]
    assert len(set(indices)) == expected
    assert all(b - a > buffer for a, b in zip(indices, indices[1:]))


def test_real_pngs_keep_natural_order_pixels_alpha_and_distinct_sizes(tmp_path):
    from PIL import Image

    source = tmp_path / "source"
    source.mkdir()
    originals = {"10.png": (40, 24), "2.png": (24, 40), "1.png": (32, 32)}
    for name, size in originals.items():
        Image.new("RGBA", size, color=(30, 40, 50, 90)).save(source / name)
    output, manifest = tmp_path / "selected", tmp_path / "plan.json"
    result = photos.prepare(source, output, manifest)
    expected = ["1.png", "2.png", "10.png"]
    assert [row["original_name"] for row in result["selected"]] == expected
    assert result["selected_count"] == len(expected) and result["source_reencoded"] is False
    for row in result["selected"]:
        assert (output / row["selected_name"]).read_bytes() == (source / row["original_name"]).read_bytes()


def test_nonfinite_candidates_never_silently_drop(methods):
    with pytest.raises(ValueError, match="invalid photo"):
        photos.select_positions([2., float("nan")], methods)


def test_over_budget_photo_directory_caps_native_inventory(tmp_path):
    from PIL import Image

    source = tmp_path / "source"
    source.mkdir()
    first = source / "1.png"
    Image.new("RGB", (24, 32), (50, 80, 30)).save(first)
    for i in range(2, 1203):
        (source / f"{i}.png").hardlink_to(first)
    selected = tmp_path / "selected"
    receipt = photos.prepare(source, selected, tmp_path / "plan.json")
    assert receipt["candidate_count"] == 1202
    assert receipt["selected_count"] == len(list(selected.iterdir())) == 1200
    assert len(list(source.iterdir())) == 1202
