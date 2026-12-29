import io
import json
import os
import sys
import unittest
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import task_media
import webhook_notify


class TaskMediaTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.root = self.home / '项目'
        self.root.mkdir()
        env = patch.dict(os.environ, HOME=str(self.home), CODEX_NOTIFY_MEDIA='1', CODEX_NOTIFY_MEDIA_DIRS='')
        env.start()
        self.addCleanup(env.stop)
        self.url = 'https://example.test/notifications/v1/hooks/codex/example'
        self.png = self.root / '封面 (2).png'
        self.png.write_bytes(b'\x89PNG\r\n\x1a\nabc')
        self.video = self.root / 'final.mp4'
        self.video.write_bytes(b'....ftypisom')
        self.event = {'hook_event_name': 'Stop', 'cwd': str(self.root), 'session_id': 's1',
                      'last_assistant_message': f'![封面]({self.png}) [下载]({self.video.as_uri()})'}

    def files(self, message):
        return task_media.collect(self.url, dict(self.event, last_assistant_message=message))

    def test_local_links_native_and_normalized_deduplicate_and_limit(self):
        with self.video.open('ab') as stream:
            stream.truncate(100 * 1024 * 1024)
        for payload in (self.event, webhook_notify.make_payload(self.event)):
            files = task_media.collect(self.url, payload)
            self.assertEqual([x['name'] for x in files], [self.png.name, self.video.name])
        self.assertEqual(len(self.files(f'[下载](final.mp4) `{self.video}`\n{self.video}')), 1)
        with self.video.open('ab') as stream:
            stream.write(b'x')
        self.assertEqual(self.files('[超限](final.mp4)'), [])
        self.assertEqual(self.files('![封面](封面%20%282%29.png)')[0]['name'], self.png.name)

    def test_invalid_file_missing_external_and_other_projects_skipped(self):
        outside = self.home / 'photo.jpg'
        outside.write_bytes(b'\xff\xd8\xff...')
        (self.root / 'alias.jpg').symlink_to(outside)
        (self.root / 'bad.png').write_text('fake image')
        self.assertEqual(self.files(f'![a]({outside}) [b](alias.jpg) [c](bad.png) [d](missing.jpg) [e](https://other/final.mp4)'), [])
        with patch.dict(os.environ, CODEX_NOTIFY_MEDIA_DIRS=str(self.home)):
            self.assertEqual(len(self.files(f'[a]({outside})')), 1)
        child = self.root / 'other'
        child.mkdir()
        (child / 'child.png').write_bytes(self.png.read_bytes())
        with patch.object(task_media.projects, 'load', return_value={child: {'webhook': 'other'}}):
            self.assertEqual(self.files('[x](other/child.png)'), [])
        generated = self.home / '.codex' / 'generated_images' / 's1' / 'image.png'
        generated.parent.mkdir(parents=True)
        generated.write_bytes(self.png.read_bytes())
        self.assertEqual(len(self.files(f'![图]({generated})')), 1)

    def test_privacy_activity_and_disabled_never_open_files(self):
        with patch.object(task_media, 'local_path', side_effect=AssertionError):
            self.assertEqual(task_media.collect(self.url + '/private', self.event), [])
            self.assertEqual(task_media.collect(self.url, dict(self.event, privacy_mode=True)), [])
            self.assertEqual(task_media.collect(self.url, dict(self.event, hook_event_name='UserPromptSubmit')), [])
            with patch.dict(os.environ, CODEX_NOTIFY_MEDIA='0'):
                self.assertEqual(task_media.collect(self.url, self.event), [])

    @patch.object(task_media, 'start')
    @patch.object(webhook_notify, 'urlopen')
    def test_only_new_servers_launch_background_worker(self, post, start):
        response = post.return_value.__enter__.return_value
        response.status = 201
        task_id = str(uuid.uuid4())
        response.read.return_value = json.dumps({'task_id': task_id}).encode()
        webhook_notify.post_json(self.url, self.event)
        start.assert_not_called()
        response.read.return_value = json.dumps({'media_upload': True, 'task_id': task_id}).encode()
        self.assertEqual(webhook_notify.post_json(self.url, self.event), 201)
        start.assert_called_once()
        sent = json.loads(post.call_args.args[0].data)
        self.assertEqual(sent['task_media'][0], {'name': self.png.name, 'size': self.png.stat().st_size})
        self.assertEqual(start.call_args.args[1], task_id)

    def test_upload_stream_and_reject_files_changed_after_stop(self):
        files = task_media.collect(self.url, self.event)
        calls = []

        def request(req, timeout):
            if req.get_method() == 'PUT':
                self.assertFalse(isinstance(req.data, bytes))
                calls.append(req.data.read())
                return io.BytesIO(b'')
            action = json.loads(req.data)['action']
            calls.append(action)
            return io.BytesIO(json.dumps({'url': 'https://bucket.oss-cn-hangzhou.aliyuncs.com/object',
                                         'headers': {}, 'ready': action == 'complete'}).encode())

        self.video.write_bytes(b'changed')
        with patch.object(task_media, 'urlopen', side_effect=request):
            task_media.run(self.url, str(uuid.uuid4()), files)
        self.assertEqual(calls, ['prepare', self.png.read_bytes(), 'complete', 'failed'])

    @patch.object(task_media, 'start')
    @patch.object(webhook_notify, 'urlopen')
    def test_legacy_image_only_server_filters_videos(self, post, start):
        response = post.return_value.__enter__.return_value
        response.status = 201
        response.read.return_value = json.dumps({'task_id': str(uuid.uuid4()), 'media_upload': True,
                                                 'media_provider': 'minimax'}).encode()
        with patch.dict(os.environ, CODEX_NOTIFY_PUBLIC_IMAGES='1'):
            webhook_notify.post_json(self.url, self.event)
        files = start.call_args.args[2]
        self.assertEqual([item['name'] for item in files], [self.png.name])
        self.assertTrue(files[0]['minimax'])
        self.assertNotIn('workspace', str(post.call_args.args[0].data))
        start.reset_mock()
        with patch.dict(os.environ, CODEX_NOTIFY_PUBLIC_IMAGES='0'):
            webhook_notify.post_json(self.url, self.event)
        start.assert_not_called()

    def test_public_upload_digest_is_computed_in_worker_and_reuse_skips_put(self):
        import hashlib
        item = dict(self.files('[图](封面%20%282%29.png)')[0], minimax=True)
        with patch.object(task_media, 'api', return_value={'ready': True}) as api, patch.dict(os.environ, CODEX_NOTIFY_PUBLIC_IMAGES='1'):
            task_media.upload(self.url, item)
        api.assert_called_once_with(self.url, 'prepare', sha256=hashlib.sha256(self.png.read_bytes()).hexdigest())


    @patch.object(task_media, 'start')
    @patch.object(webhook_notify, 'urlopen')
    def test_minimax_video_negotiation_preserves_order_and_respects_each_switch(self, post, start):
        import hashlib
        response = post.return_value.__enter__.return_value
        response.status = 201
        response.read.return_value = json.dumps({'task_id': str(uuid.uuid4()), 'media_upload': True,
                                                 'media_provider': 'minimax', 'media_public_videos': True}).encode()
        for images, videos, expected in [('1', '1', [self.png.name, self.video.name]),
                                         ('0', '1', [self.video.name]), ('1', '0', [self.png.name])]:
            with patch.dict(os.environ, CODEX_NOTIFY_PUBLIC_IMAGES=images, CODEX_NOTIFY_PUBLIC_VIDEOS=videos):
                webhook_notify.post_json(self.url, self.event)
                sent = json.loads(post.call_args.args[0].data)
                self.assertEqual(bool(sent.get('task_media_public_videos')), videos == '1')
                files = start.call_args.args[2]
                self.assertEqual([item['name'] for item in files], expected)
                if videos == '1':
                    with patch.object(task_media, 'api', return_value={'ready': True}) as api:
                        task_media.upload(self.url, files[-1])
                    api.assert_called_once_with(self.url, 'prepare', sha256=hashlib.sha256(self.video.read_bytes()).hexdigest())
