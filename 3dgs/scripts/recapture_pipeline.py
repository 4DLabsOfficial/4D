"""Production entrypoint: joint SP/LightGlue SfM and standard Brush only."""

from recapture_joint_pipeline import main, prepared_images


def progress_event(state):
    """Compatibility for existing progress readers; never choose an algorithm."""
    stage = state["stage"]
    phase = ("training" if stage in {"training", "trainingSplats"} else
             "exporting" if stage in {"exporting", "completed", "verifying_result"} else "colmap")
    percent = state.get("stage_progress")
    return phase, state["progress"] if percent is None else percent, state.get("message") or "Processing recapture"


if __name__ == "__main__":
    main()
