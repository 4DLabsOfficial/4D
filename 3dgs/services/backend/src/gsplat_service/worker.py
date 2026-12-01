from __future__ import annotations

import socket

from .celery_app import celery_app
from .config import get_settings


def run() -> None:
    settings = get_settings()
    hostname = f"gpu{settings.worker_gpu_id}@{socket.gethostname()}"
    celery_app.worker_main(
        [
            "worker",
            "--loglevel=INFO",
            "--queues=gpu",
            "--concurrency=1",
            "--pool=solo",
            f"--hostname={hostname}",
        ]
    )
