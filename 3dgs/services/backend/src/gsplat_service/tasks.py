from __future__ import annotations

from .celery_app import celery_app
from .config import get_settings
from .database import standalone_session_factory
from .pipeline import PipelineRunner


@celery_app.task(bind=True, name="gsplat.run_training")
def run_training(self, job_id: str) -> dict:
    settings = get_settings()
    runner = PipelineRunner(settings, standalone_session_factory())
    return runner.run(job_id)
