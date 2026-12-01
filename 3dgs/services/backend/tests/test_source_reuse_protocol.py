import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from gsplat_service.external_protocol import ExternalJobIO, ExternalProtocolError
from gsplat_service.models import ExternalJob, Job
from test_external_protocol import TOKEN, external_request, make_service


@pytest.mark.parametrize("expiry", ["fresh", "expired"])
def test_actual_external_rerun_reuses_same_dataset_raw_not_old_geometry(
    tmp_path, sample_video, monkeypatch, expiry
):
    client, settings, queued = make_service(tmp_path)
    settings.source_reuse_enabled = True
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with client:
        first = client.post('/v1/3dgs/jobs', headers=headers,
                            json=external_request(sample_video, job_id='3dgs_104_old')).json()
        old = first['external_job_id']
        raw = settings.jobs_dir / old / 'source/input.mp4'
        raw.parent.mkdir(parents=True); raw.write_bytes(sample_video.read_bytes())
        with client.app.state.session_factory() as session:
            job = session.get(Job, old)
            job.status = job.stage = 'completed'
            job.completed_at = datetime.now(timezone.utc)
            external = session.query(ExternalJob).filter_by(internal_job_id=old).one()
            external.request_json = None  # Normal successful-publication scrubbing.
            session.commit()
        body = external_request(sample_video, job_id='3dgs_104_new')
        body['input']['files'][0]['url'] += '-new-signed-ticket'
        new = client.post('/v1/3dgs/jobs', headers=headers, json=body).json()['external_job_id']
        io = ExternalJobIO(settings, client.app.state.session_factory)
        monkeypatch.setattr('gsplat_service.external_protocol.download_verified',
                            lambda *a, **k: pytest.fail('must not download the same original'))
        if expiry == 'expired':
            with client.app.state.session_factory() as session:
                external = session.query(ExternalJob).filter_by(internal_job_id=new).one()
                request = json.loads(external.request_json)
                request['expires_at'] = (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
                external.request_json = json.dumps(request); session.commit()
            with pytest.raises(ExternalProtocolError, match='expired'):
                io.download_source(new, settings.jobs_dir / new / 'source')
            assert not (settings.jobs_dir/new).exists()
        else:
            path = io.download_source(new, settings.jobs_dir / new / 'source')
            assert path.read_bytes() == sample_video.read_bytes() == raw.read_bytes()
            assert list(path.parent.iterdir()) == [path]
            assert not (settings.jobs_dir/new/'ooosplat').exists()
            record = json.loads(next((settings.data_root/'runtime-source-index').glob('*.json')).read_text())
            assert record['sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert len(queued) == 2  # Source reuse never creates another reconstruction.
