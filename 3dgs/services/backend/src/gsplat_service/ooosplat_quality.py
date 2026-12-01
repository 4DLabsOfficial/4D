"""Quality identifiers for the pinned, unmodified OOOSplat CLI presets.

Keep existing reconstruction jobs balanced and keep retired Stage5 aliases
separate. No old job or legacy ``preset=high`` request is reinterpreted.
"""

from typing import Literal

Quality = Literal["fast", "balanced", "high"]
ITERATIONS = {"fast": 8000, "balanced": 15000, "high": 30000}
FPS = {"fast": 6, "balanced": 8, "high": 12}
NAMES = {"fast": "Fast", "balanced": "Standard", "high": "Detailed"}


def quality_preset(quality: str) -> str:
    if quality not in ITERATIONS:
        raise ValueError("unknown OOOSplat quality")
    return "reconstruction" if quality == "balanced" else f"ooosplat-{quality}"


def preset_quality(preset: str) -> Quality:
    if preset == "ooosplat-fast":
        return "fast"
    if preset == "ooosplat-high":
        return "high"
    return "balanced"
