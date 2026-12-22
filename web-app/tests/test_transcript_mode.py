"""Model defaults, explicit overrides and queued transcription requests."""
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import create_app, db, tasks
from app.models import ApiKey, Dictation, Job, Meeting, SpeechModel, User
from config import Config


class TranscriptModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)

        class TestConfig(Config):
            TESTING = True
            WTF_CSRF_ENABLED = False
            SQLALCHEMY_DATABASE_URI = 'sqlite:///' + str(root / 'test.db')
            UPLOAD_FOLDER = str(root / 'uploads')
            AUDIO_STORAGE_PATH = str(root / 'audio')

        self.app = create_app(TestConfig)
        self.client = self.app.test_client()
        self.headers = {'Authorization': 'Bearer test-key'}
        with self.app.app_context():
            uid = User.query.first().id
            db.session.add(ApiKey(user_id=uid, name='test', prefix='test',
                                  key_hash=hashlib.sha256(b'test-key').hexdigest()))
            db.session.commit()
        with self.client.session_transaction() as session:
            session['_user_id'] = str(uid)
        self.form = dict(name='Nano', display_name='Nano', provider='whisper_local',
                         model_id='asr', speaker_mode='both', is_active='on',
                         supports_transcript_mode='on', default_transcript_mode='clean',
                         endpoint_url='http://backend/v1/audio/transcriptions')
        self.assertEqual(self.client.post('/admin/speech-model', data=self.form).status_code, 302)
        with self.app.app_context():
            self.model_id = SpeechModel.query.filter_by(name='Nano').one().id

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def submit(self, model='Nano', **fields):
        return self.client.post('/v1/audio/transcriptions', headers=self.headers, data={
            'model': model, 'file': (io.BytesIO(b'audio'), 'test.wav'), **fields,
        })

    def test_api_aliases_override_and_legacy_requests(self):
        self.client.post('/admin/speech-model', data={
            **self.form, 'name': 'Raw', 'default_transcript_mode': 'verbatim',
        })
        with patch.object(tasks.requests, 'post', return_value=Mock(ok=True)) as post, \
             patch.object(tasks.requests, 'get', return_value=Mock(ok=True)) as get, \
             patch.object(tasks.time, 'sleep'):
            post.return_value.json.return_value = {'task_id': 'test'}
            get.return_value.json.return_value = {'status': 'completed', 'result': {'text': 'ok'}}
            for name, fields, expected in [
                ('Nano', {}, 'clean'), ('Raw', {}, 'verbatim'),
                ('Nano', {'transcript_mode': 'verbatim'}, 'verbatim'),
                ('Raw', {'transcript_mode': 'clean'}, 'clean'),
            ]:
                response = self.submit(name, language='de', **fields)
                self.assertEqual(response.json, {'text': 'ok'})
                self.assertEqual(post.call_args.kwargs['data'], {
                    'model': 'asr', 'language': 'de', 'async': 'true', 'transcript_mode': expected,
                })
            self.assertEqual(self.submit('Local Whisper').status_code, 200)
            self.assertNotIn('transcript_mode', post.call_args.kwargs['data'])

    def test_async_snapshots_default_when_submitted(self):
        with patch.object(tasks, '_api_task_update'), patch.object(tasks, 'get_app', return_value=self.app), \
             patch.object(tasks.process_api_transcription, 'delay') as enqueue, \
             patch.object(tasks, '_whisper_local_async', return_value='ok') as transcribe:
            self.assertEqual(self.submit(**{'async': 'true'}).status_code, 202)
            self.client.post(f'/admin/speech-model/{self.model_id}', data={
                **self.form, 'default_transcript_mode': 'verbatim',
            })
            result = tasks.process_api_transcription.run(*enqueue.call_args.args, **enqueue.call_args.kwargs)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(transcribe.call_args.kwargs['transcript_mode'], 'clean')
            self.submit()
            self.assertEqual(transcribe.call_args.kwargs['transcript_mode'], 'verbatim')

    def test_invalid_or_disabled_mode_rejected_before_upload(self):
        for model, mode in [('Nano', 'summary'), ('Nano', ''), ('Local Whisper', 'clean')]:
            res = self.submit(model, transcript_mode=mode, **{'async': 'true'})
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.json['error']['type'], 'invalid_request_error')
        for endpoint, field in [('upload', 'file'), ('upload-audio', 'audio')]:
            res = self.client.post('/api/' + endpoint, data={
                field: (io.BytesIO(b'audio'), 'test.wav'), 'speech_model_id': self.model_id,
                'transcript_mode': 'invalid',
            })
            self.assertEqual(res.status_code, 400)
        self.assertFalse(list(Path(self.app.config['UPLOAD_FOLDER']).iterdir()))

    def test_admin_disables_modes_for_external_providers(self):
        for provider in ('openai', 'azure'):
            self.client.post(f'/admin/speech-model/{self.model_id}', data={**self.form, 'provider': provider})
            with self.app.app_context():
                model = db.session.get(SpeechModel, self.model_id)
                self.assertFalse(model.supports_transcript_mode)
                self.assertEqual(model.default_transcript_mode, 'verbatim')
            self.assertEqual(self.submit(transcript_mode='clean').status_code, 400)

    def test_upload_and_recording_modes_reach_worker(self):
        for kind, field, table, mode in [('transcription', 'file', Job, None),
                                         ('meeting', 'file', Meeting, 'verbatim'),
                                         ('meeting', 'audio', Meeting, 'clean'),
                                         ('dictation', 'audio', Dictation, 'verbatim')]:
            url = '/api/upload' if field == 'file' else '/api/upload-audio'
            worker = getattr(tasks, 'process_' + kind)
            data = {field: (io.BytesIO(b'audio'), 'test.wav'), 'speech_model_id': self.model_id,
                    'job_type': kind}
            if mode:
                data['transcript_mode'] = mode
            with self.subTest(kind=kind, field=field), patch.object(worker, 'delay') as enqueue, \
                 patch('app.routes.api._extract_audio_duration', return_value=1), \
                 patch.object(tasks, 'get_app', return_value=self.app), \
                 patch.object(tasks, '_whisper_local_async', return_value='ok') as transcribe:
                res = self.client.post(url, data=data)
                self.assertEqual(res.status_code, 200)
                with self.app.app_context():
                    record = table.query.filter_by(public_id=res.json['job_id']).one()
                    self.assertEqual(record.transcript_mode, mode or 'clean')
                self.assertEqual(worker.run(*enqueue.call_args.args)['status'], 'completed')
                self.assertEqual(transcribe.call_args.kwargs['transcript_mode'], mode or 'clean')

    def test_mode_controls_render(self):
        for route in ('/meeting', '/dictation', '/transcription'):
            page = self.client.get(route).get_data(as_text=True)
            self.assertIn('id="transcriptMode"', page)
            self.assertIn('value="clean"', page)
            self.assertIn('value="verbatim"', page)
        self.assertIn('name="default_transcript_mode"', self.client.get('/admin/').get_data(as_text=True))
        self.assertIn('transcript_mode', self.client.get('/api-keys').get_data(as_text=True))
