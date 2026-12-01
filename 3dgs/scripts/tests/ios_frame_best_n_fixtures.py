"""Generate single-video parity vectors from the pinned server selector."""

import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "third_party/sharp-frames"))
from sharp_frames.selection_methods import select_best_n_frames_core


def main():
    rand = random.Random(476193)
    fixtures = []
    for length in (0, 1, 2, 4, 5, 79, 80, 108, 331, 4800, 4801, 17973):
        for sample_type in ("tied", "alternating", "varied"):
            if sample_type == "tied":
                scores = [2] * length
            elif sample_type == "alternating":
                scores = [i % 13 for i in range(length)]
            else:
                scores = [round(rand.random() ** 3 * 1000, 4) for _ in range(length)]
            chosen = select_best_n_frames_core(
                [{"index": i, "sharpnessScore": score} for i, score in enumerate(scores)],
                min(length, 1200), 3,
            )
            fixtures.append({"label": f"{sample_type}-{length}", "scores": scores,
                             "expected": [frame["index"] for frame in chosen]})
    print(json.dumps(fixtures, separators=(",", ":")))


if __name__ == "__main__":
    main()
