import base64
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import codex_hook_agent as agent
import pair_project
import projects
import result_crypto as crypto
import task_media
import webhook_notify as webhook


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip('=')


@unittest.skipUnless(shutil.which('node'), 'Encrypted bindings need Node.js')
class EncryptedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patcher = patch.object(Path, 'home', return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.code, self.token = b64(os.urandom(32)), b64(os.urandom(32))
        self.pair, png = crypto.begin(self.code, 'machine', 'remote')
        self.assertTrue(png.startswith(b'\x89PNG'))
        phone = crypto.box(action='pair', code=self.code, mode='remote', scope='project')['desktop']
        data = ':'.join(['codex-project', '3', self.code, self.pair['desktop'], 'machine', 'remote', phone])
        mac = hmac.new(base64.urlsafe_b64decode(self.pair['secret'] + '='), data.encode(), hashlib.sha256)
        self.reply = dict(phone=phone, proof=mac.hexdigest(), id=str(uuid.uuid4()))
        self.url = 'codex+https://example.invalid/hooks/codex/' + self.token
        self.event = dict(hook_event_name='Stop', cwd=str(self.home), session_id='local-session',
                          turn_id='local-turn', last_assistant_message='private-result', transcript_path='/private/file')

    def bind(self):
        crypto.finish(self.token, self.code, 'machine', 'remote', self.pair, self.reply)

    def test_key_replacement_or_context_change_aborts(self):
        with self.assertRaises(ValueError):
            crypto.finish(self.token, self.code, 'project', 'remote', self.pair, self.reply)
        self.reply['phone'] = b64(os.urandom(32))
        with self.assertRaises(ValueError):
            self.bind()
        self.assertFalse(crypto.directory(self.token).exists())

    def test_no_cleartext_fallback_or_media_with_missing_key(self):
        with patch.object(webhook, 'urlopen') as send, self.assertRaises(RuntimeError):
            webhook.post_json(self.url, webhook.make_payload(self.event))
        send.assert_not_called()
        self.assertEqual(task_media.collect(self.url, self.event), [])
        self.assertEqual(projects.token_of(self.url), self.token)
        self.assertEqual(agent.agent_base_and_token(self.url), ('https://example.invalid/agent', self.token))

    def test_machine_native_and_retry_never_send_raw_event(self):
        self.bind()
        self.assertNotIn(self.pair['secret'], (crypto.directory(self.token) / 'binding.json').read_text())
        with patch.object(webhook, 'urlopen') as send, patch.object(task_media, 'collect') as collect, \
                patch.dict(os.environ, CODEX_NOTIFY_WEBHOOK_URL=self.url), patch.object(sys, 'argv', ['hook', '--native']), \
                patch.object(sys, 'stdin', io.StringIO(json.dumps(self.event))), patch.object(sys, 'stdout', io.StringIO()):
            send.return_value.__enter__.return_value.status = 201
            webhook.main()
            webhook.post_json(self.url, webhook.make_payload(self.event))
            collect.assert_not_called()
            self.assertEqual(send.call_count, 2)
        a, b = [json.loads(call.args[0].data) for call in send.call_args_list]
        self.assertNotEqual(a['encryption']['nonce'], b['encryption']['nonce'])
        self.assertEqual(a['task'], b['task'])
        for val in ('local-session', 'local-turn', 'private-result', '/private/file', str(self.home)):
            self.assertNotIn(val, json.dumps(a))
        active = crypto.protect(self.token, webhook.make_activity_payload('local-session'))
        self.assertEqual(active['session_id'], a['task']['session_id'])
        job = crypto.resolve(self.token, a['task'])
        self.assertEqual(job['cwd'], str(self.home))
        self.assertEqual(job['session_id'], 'local-session')
        with self.assertRaises(ValueError):
            crypto.resolve(self.token, dict(a['task'], session_id='wrong'))
        with self.assertRaises(ValueError):
            crypto.resolve(self.token, dict(a['task'], cwd='../../secret'))

    def test_old_server_and_private_mode_never_activate_v3(self):
        with patch.object(pair_project, 'post', return_value={'mode': 'notify', 'scope': 'project'}):
            for mode in ('private', 'notify'):
                with self.assertRaises(ValueError):
                    pair_project.invite(self.home, 'https://example.invalid', mode, False, encrypt=True)

    def test_v4_first_pair_and_recovery_reuse_the_original_binding(self):
        holder = {}
        begin = crypto.transfer_qr
        wrap = crypto.wrap

        def make_qr(invite):
            temp, png = begin(invite)
            phone = crypto.new_binding()['keys']['phone']
            purpose = 'restore' if invite['restore'] else 'new'
            msg = ':'.join(['codex-project', '4', invite['code'], temp['desktop'], 'project', 'notify',
                            purpose, invite['key_id'], phone])
            secret = base64.urlsafe_b64decode(temp['secret'] + '=')
            holder['claim'] = dict(phone=phone, proof=hmac.new(secret, msg.encode(), 'sha256').hexdigest())
            return temp, png

        def capture(*args):
            packet, receipt = wrap(*args)
            holder['receipt'] = receipt
            return packet, receipt

        def post(url, data, token=None):
            if url.endswith('/start'):
                self.assertEqual(token, self.token if data['restore'] else None)
                holder['key_id'] = data['key_id']
                holder['delivered'] = False
                return dict(data, version=4, code=b64(os.urandom(32)), token=self.token,
                            expires_in=300, **({} if not data['restore'] else dict(scope='project', mode='notify')))
            self.assertEqual(token, self.token)
            if url.endswith('/deliver'):
                self.assertNotIn('privateKey', json.dumps(data))
                holder['delivered'] = True
                return {'ok': True}
            if not holder['delivered']:
                return {'claim': holder['claim']}
            return dict(done=True, id=self.reply['id'], receipt=holder['receipt'], key_id=holder['key_id'])

        with patch.object(pair_project, 'post', side_effect=post), patch.object(pair_project.time, 'sleep'), \
                patch.object(crypto, 'transfer_qr', side_effect=make_qr), patch.object(crypto, 'wrap', side_effect=capture), \
                patch('builtins.print'), patch('hook_health.check'), patch.object(webhook, 'configured_url', return_value=''):
            with patch.object(sys, 'argv', ['projects.py', 'qr', str(self.home), '--mode', 'notify',
                                            '--encrypt', '--no-open', '--api', 'https://example.invalid']):
                projects.main()
            before = projects.registry().read_bytes()
            original = crypto.load_binding(self.token)
            self.assertTrue(original['receiver'])
            for command in (['restore'], ['qr', '--encrypt'], ['qr', '--encrypt', '--replace']):
                with patch.object(sys, 'argv', ['projects.py', command[0], str(self.home), '--no-open', *command[1:]]):
                    projects.main()
                self.assertEqual(projects.registry().read_bytes(), before)
                self.assertEqual(crypto.load_binding(self.token), original)
                self.assertFalse(list(projects.registry().parent.glob('codex-pair-*.png')))

    def test_restore_machine_preserves_connection_and_missing_keys_never_regenerate(self):
        with patch.dict(os.environ, CODEX_NOTIFY_WEBHOOK_URL='', CODEX_NOTIFY_URL_FILE=''), \
                patch.object(webhook, 'configured_url', return_value=self.url), \
                patch.object(sys, 'argv', ['projects.py', 'restore', '--machine', '--no-open']), \
                patch.object(crypto, 'new_binding') as new, patch.object(pair_project, 'post') as post:
            with self.assertRaisesRegex(ValueError, '原绑定'):
                projects.main()
            new.assert_not_called()
            post.assert_not_called()
            with patch.object(pair_project, 'restore') as restore:
                projects.main()
                restore.assert_called_once_with(self.url, None, True, None, False)
