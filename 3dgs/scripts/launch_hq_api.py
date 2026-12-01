"""Loopback-only experiment admission API; never start a second coordinator."""

import argparse
import os
from pathlib import Path

import uvicorn
from gsplat_service.config import Settings
from pydantic import SecretStr


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", choices=(8770, 8771), type=int, default=8770)
    parser.add_argument(
        "--dense-refinement", choices=("official", "extended"), default="official"
    )
    args = parser.parse_args()
    settings = Settings(
        _env_file=[
            "/data/axzt/3dgs_app/config/stage4-release.env",
            "/data/axzt/3dgs_app/config/stage5-overrides.env",
            "/data1/axzt/3dgs_app/config/data1-storage.env",
            "/data1/axzt/3dgs_app/config/mobile-local-web.env",
        ]
    )
    if not settings.stage4_enabled or settings.reconstruction_variant != "stage5":
        raise RuntimeError("expected existing Stage5 FIFO coordinator")
    if settings.data_root.resolve() != Path("/data1/axzt/3dgs_app"):
        raise RuntimeError("unexpected shared App storage root")
    settings.pin_pipeline_on_admission = True
    settings.scene_quality_profile = "ooosplat-hq"
    settings.scene_dense_refinement = args.dense_refinement
    settings.worldmirror_pipeline_script = (
        Path(__file__).resolve().parent / "run_scene_hybrid_experiment.sh"
    )
    settings.mobile_web_dir = None  # Existing production App is the UI.
    # api.py creates a module-level app. Initialize its shared DB configuration
    # first, rather than accidentally creating a default DB in this worktree.
    for name in type(settings).model_fields:
        value = getattr(settings, name)
        if value is not None:
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            os.environ[f"GSPLAT_{name.upper()}"] = str(value)
    os.environ.pop("GSPLAT_MOBILE_WEB_DIR", None)
    from gsplat_service.api import create_app

    uvicorn.run(
        create_app(settings), host="127.0.0.1", port=args.port, access_log=False
    )


if __name__ == "__main__":
    main()
