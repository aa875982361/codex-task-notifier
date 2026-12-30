import io
import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import codex_app_server
import hook_health
import media_queue
import task_media
import webhook_notify


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cwd = self.home / 'work'
        self.cwd.mkdir()
        self.url = 'https://example.test/hooks/codex/secret-token'
        self.id = str(uuid.uuid4())
        env = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                         CODEX_HOME=str(self.home / '.codex'), CODEX_NOTIFY_WEBHOOK_URL=self.url,
                         CODEX_NOTIFY_MEDIA='1', CODEX_NOTIFY_AUTO_MEDIA='1', CODEX_NOTIFY_MEDIA_DIRS='')
        env.start()
        self.addCleanup(env.stop)
        self.session = 'session'
        self.png = self.home / '.codex/generated_images/session/render.png'
        self.png.parent.mkdir(parents=True)
        self.png.write_bytes(b'\x89PNG\r\n\x1a\nresult')
        self.record = self.home / '.codex/sessions/2026/12/30/rollout-date-session.jsonl'
        self.record.parent.mkdir(parents=True)
        self.event = dict(session_id=self.session, turn_id='new', hook_event_name='Stop',
                          last_assistant_message='done', cwd=str(self.cwd))
        self.item = dict(type='Extension', kind='image_gen.generation', status='completed', savedPath=str(self.png))

    def append(self, item, **kw):
        payload = dict(type='item_completed', thread_id=self.session, turn_id='new', item=item)
        with self.record.open('a') as stream:
            stream.write(json.dumps(dict(type='event_msg', payload={**payload, **kw})) + '\n')

    def collect(self):
        return task_media.collect(self.url, self.event)

    def test_exact_turn_only_no_directory_scan_or_inputs(self):
        private = self.cwd / 'private.png'
        private.write_bytes(self.png.read_bytes())
        other = dict(self.item, savedPath=str(private))
        self.append(other, turn_id='old')
        self.append(other, thread_id='other')
        self.append(dict(other, status='failed'))
        self.append(dict(other, type='imageView'))
        self.append(dict(other, kind='another.generation'))
        self.append(dict(type='agentMessage', text=str(private)))
        self.append(dict(self.item, inputImages=[dict(path=str(private))]))
        self.assertEqual([x['name'] for x in self.collect()], ['render.png'])
        with patch.dict(os.environ, CODEX_NOTIFY_AUTO_MEDIA='0'):
            self.assertEqual(self.collect(), [])
        self.event['last_assistant_message'] = f'![img]({self.png})'
        self.assertEqual(len(self.collect()), 1)
        self.event['turn_id'] = 'absent'
        self.event['last_assistant_message'] = ''
        self.assertEqual(self.collect(), [])

    def test_authorized_temp_video_and_completed_render_command(self):
        video = self.home / 'temp/out.mp4'
        video.parent.mkdir()
        video.write_bytes(b'....ftypisom')
        self.append(dict(type='videoGeneration', savedPath=str(video), status='completed'))
        self.assertEqual(self.collect(), [])
        with patch.dict(os.environ, CODEX_NOTIFY_MEDIA_DIRS=str(video.parent)):
            self.assertEqual(self.collect()[0]['name'], 'out.mp4')
        out = self.cwd / 'final.mp4'
        out.write_bytes(video.read_bytes())
        now = time.time() * 1000
        render = dict(type='CommandExecution', command=['sh', '-lc', 'ffmpeg -i input.mov final.mp4'],
                      cwd=str(self.cwd), status='completed', exit_code=0)
        self.append(render, started_at_ms=now - 6000, completed_at_ms=now - 3000)
        self.append(dict(render, command=['sh', '-lc', 'ffmpeg -i x y && echo final.mp4']),
                    started_at_ms=now, completed_at_ms=now)
        self.assertEqual(self.collect(), [])
        self.append(render, started_at_ms=now, completed_at_ms=now)
        self.assertEqual(self.collect()[0]['name'], 'final.mp4')

    def test_privacy_does_not_read_records_or_send_local_metadata(self):
        self.append(self.item)
        with patch.object(task_media.turn_media, 'records', side_effect=AssertionError):
            for event in [dict(self.event, privacy_mode=True), dict(self.event, hook_event_name='UserPromptSubmit')]:
                self.assertEqual(task_media.collect(self.url, event), [])
        with patch.object(webhook_notify, 'urlopen') as post:
            response = post.return_value.__enter__.return_value
            response.status, response.read.return_value = 200, b'{}'
            webhook_notify.post_json(self.url, webhook_notify.make_payload(self.event),
                                     source={'transcript_path': str(self.record)})
            body = json.loads(post.call_args.args[0].data)
            self.assertEqual(body['task_media'][0]['name'], 'render.png')
            self.assertNotIn(str(self.record), str(body))
            self.assertNotIn(str(self.png), str(body))

    def test_agent_captures_actual_turn_without_other_threads(self):
        client = Mock()
        def completed(turn, item):
            return dict(method='item/completed', params=dict(threadId='session', turnId=turn, item=item))
        client.receive.side_effect = [
            completed('old', self.item),
            completed('actual', dict(self.item, type='imageGeneration')),
            completed('actual', dict(type='agentMessage', text='ok')),
            dict(method='turn/completed', params=dict(threadId='session', turn=dict(id='actual', status='completed')))]
        source = {}
        self.assertEqual(codex_app_server._wait(client, 'session', 'actual', Mock(), source), ('session', 'ok'))
        self.assertEqual(source, {'turn_id': 'actual', 'outputs': [(str(self.png), None, None)]})

    def test_resume_missing_parts_and_confirmation_without_second_put(self):
        self.append(self.item)
        item = dict(self.collect()[0], resumable=True)
        part = dict(url='https://test.aliyuncs.com/object', headers={}, offset=8, length=item['size'] - 8)
        def send(request, timeout):
            self.assertEqual(request.data.read(), b'result')
            self.assertEqual(request.data.read(), b'')
            return io.BytesIO()
        with patch.object(task_media, 'api', side_effect=[{'parts': [part]}, TimeoutError(), {'ready': True}]) as api, \
                patch.object(task_media, 'urlopen', side_effect=send) as put, patch.object(time, 'sleep'):
            self.assertTrue(task_media.upload(self.url, item))
            self.assertEqual(put.call_count, 1)
            self.assertEqual([c.args[1] for c in api.call_args_list], ['prepare', 'complete', 'complete'])
        logs = (self.home / '.codex/logs/codex-task-media.jsonl').read_text()
        for value in ['identified', 'progress', 'TimeoutError']:
            self.assertIn(value, logs)
        for value in ['secret-token', str(self.home), 'aliyuncs.com']:
            self.assertNotIn(value, logs)

    def test_restart_retry_only_failed_slot_and_recheck_binding(self):
        self.append(self.item)
        files = [dict(self.collect()[0], resumable=True, done=True), dict(self.collect()[0], resumable=True)]
        with patch.object(media_queue, 'spawn'):
            media_queue.enqueue(self.url, self.id, files)
        path = media_queue.directory() / (self.id + '.json')
        self.assertNotIn('secret-token', path.read_text())
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        with patch.dict(os.environ, CODEX_NOTIFY_WEBHOOK_URL=self.url + '-new'), self.assertRaises(PermissionError):
            media_queue.process(path)
        with patch.object(task_media, 'upload', return_value=False):
            self.assertTrue(media_queue.process(path))
        with patch.object(task_media, 'api', return_value={'retry': [0, 1, 12]}), \
                patch.object(task_media, 'upload', return_value=True) as upload:
            self.assertFalse(media_queue.process(path))
            self.assertFalse(path.exists())
            self.assertEqual(upload.call_count, 1)
            self.assertTrue(upload.call_args.args[0].endswith('/1'))

    def test_http_failure_redacts_secrets(self):
        error = HTTPError(self.url, 502, 'private', {}, io.BytesIO(b'{"error":"storage_error","token":"secret-token"}'))
        with patch.object(task_media, 'urlopen', side_effect=error), self.assertRaises(HTTPError):
            task_media.api(self.url, 'prepare')
        logs = (self.home / '.codex/logs/codex-task-media.jsonl').read_text()
        self.assertIn('502', logs)
        self.assertIn('storage_error', logs)
        self.assertNotIn('secret-token', logs)

    def test_hook_trust_checks_only_plugin_and_never_writes(self):
        hooks = [dict(eventName=name, source='plugin', pluginId='codex-task-notifier@personal',
                      enabled=True, trustStatus='trusted') for name in sorted(hook_health.REQUIRED)]
        data = {'data': [{'hooks': hooks}]}
        self.assertEqual(hook_health.problems(data), [])
        hooks[0]['trustStatus'] = 'modified'
        hooks[1]['enabled'] = False
        hooks[2]['pluginId'] = 'another@personal'
        self.assertEqual(hook_health.problems(data), sorted(hook_health.REQUIRED))

    def test_history_only_backfills_the_named_turn_and_rechecks_public_consent(self):
        self.append(self.item)
        self.append(dict(self.item, savedPath=str(self.cwd / 'other.png')), turn_id='other')
        ack = dict(task_id=self.id, media_upload=True, media_retry=True, media_provider='minimax')
        with patch.object(task_media, 'api', return_value=ack) as api, patch.object(task_media, 'start') as start, \
                patch('builtins.print'), patch.dict(os.environ, CODEX_NOTIFY_PUBLIC_IMAGES='1'):
            media_queue.backfill(self.id, self.session, 'new', self.cwd)
            self.assertEqual(api.call_args.kwargs['task_media'], [{'name': self.png.name, 'size': self.png.stat().st_size}])
            item = start.call_args.args[2][0]
            with patch.dict(os.environ, CODEX_NOTIFY_PUBLIC_IMAGES='0'), self.assertRaises(PermissionError):
                media_queue.authorize(item, media_queue.fingerprint(self.url))
            with self.assertRaises(SystemExit):
                media_queue.backfill(self.id, self.session, 'missing', self.cwd)
            self.assertEqual(api.call_count, 1)

    def test_generated_only_excludes_links_previews_and_symlinks(self):
        alias = self.cwd / 'alias.png'
        alias.symlink_to(self.png)
        self.append(dict(self.item, savedPath=str(alias)))
        self.append(dict(type='CommandExecution', command=['magick', 'identify', str(self.png)],
                         exit_code=0, status='completed'), started_at_ms=1, completed_at_ms=time.time() * 1000)
        self.event['last_assistant_message'] = f'![input]({self.png})'
        with patch.dict(os.environ, CODEX_NOTIFY_LINKED_MEDIA='0'):
            self.assertEqual(self.collect(), [])
