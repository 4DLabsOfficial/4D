from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PipelinePreset:
    fps: int
    iterations: int

    @property
    def algorithm(self) -> str:
        return (
            "worldmirror2-chunks-colmap42-sequential-loop-sim3-"
            "gsplat-default-sh3-multigpu"
        )

    @property
    def requires_checkpoint(self) -> bool:
        return self.iterations > 0


PRESETS: dict[str, PipelinePreset] = {
    "reconstruction": PipelinePreset(
        fps=8,
        iterations=10_000,
    ),
}

# Old jobs remain readable.  If one was queued before this single-pipeline
# release, or is explicitly retried, it must run the current reconstruction
# algorithm instead of reviving a retired product mode.
LEGACY_PRESET_ALIASES: dict[str, str] = {
    "preview": "reconstruction",
    "high": "reconstruction",
    "standard": "reconstruction",
}


def resolve_preset(name: str) -> PipelinePreset | None:
    return PRESETS.get(LEGACY_PRESET_ALIASES.get(name, name))
