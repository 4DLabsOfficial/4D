"""Read-only production inventory for a safe stage4 handover; never prints secrets."""
import json
from pathlib import Path

from gsplat_service.config import Settings
from gsplat_service.database import create_database_engine, create_session_factory
from gsplat_service.models import Job, Upload
from sqlalchemy import func, select

settings = Settings(_env_file=[
    "/data/axzt/3dgs_app/config/service.env",
    "/data/axzt/3dgs_app/config/stage3-release.env",
])
factory = create_session_factory(create_database_engine(settings))
with factory() as session:
    status = dict(session.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    active = session.scalars(select(Job).where(Job.status.in_(["running", "queued"]))).all()
    uploads = session.scalars(select(Upload).where(Upload.status == "ready")).all()
    print(json.dumps({
        "status_counts": status,
        "active": [{"id": j.id, "status": j.status, "stage": j.stage, "progress": j.progress}
                   for j in active],
        "uploads": [{"id": u.id, "filename": u.filename, "storage_path": u.storage_path,
                     "content_type": u.content_type, "size_bytes": u.size_bytes,
                     "sha256": u.actual_sha256,
                     "exists": bool(u.storage_path and Path(u.storage_path).exists())}
                    for u in uploads],
    }, ensure_ascii=False, indent=2))
