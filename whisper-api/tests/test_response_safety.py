"""Public errors are independent of engine exception details."""
import io
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from flask import Flask

from engines import EngineUnavailable, InvalidTranscriptionRequest
from transcription_core import register_routes


@pytest.mark.parametrize('error,code', [(InvalidTranscriptionRequest, 400), (EngineUnavailable, 503), (RuntimeError, 500)])
@pytest.mark.parametrize('timeout,background', [(0, False), (2, False), (0, True)])
def test_engine_details_stay_private(error, code, timeout, background):
    engine = Mock()
    engine.transcribe.side_effect = error('private diagnostic')
    app = Flask(__name__)
    register_routes(app, engine, lambda: True, timeout_fn=lambda: timeout)
    client = app.test_client()
    url = '/v1/audio/transcriptions'
    response = client.post(url, data={'file': (io.BytesIO(b'audio'), 'test.wav'), 'async': str(background)})
    if background:
        assert response.status_code == 202
        task = f"{url}/{response.json['task_id']}"
        for _ in range(100):
            response = client.get(task)
            if response.json['status'] != 'processing':
                break
            time.sleep(0.01)
        assert response.json['status'] == 'failed'
    else:
        assert response.status_code == code
        if code == 503:
            assert response.headers['Retry-After'] == '10'
        if code == 500:
            assert response.json['error']['error_id']
    assert engine.transcribe.called
    assert b'private diagnostic' not in response.data


def test_language_links_and_download_status_use_text_only():
    root = Path(__file__).resolve().parents[1]
    template = (root / 'templates/base.html').read_text()
    assert "url_for('set_language'" in template
    assert 'onchange=' not in template
    assert 'innerHTML' not in (root / 'static/admin.js').read_text()
