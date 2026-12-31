import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import codex_hook_agent as agent
import task_inputs


class TestInputs(unittest.TestCase):
    def setUp(self):
        self.route = {"binding": str(uuid.uuid4()), "remote": True,
                      "webhook": "https://example.test/notifications/v1/hooks/codex/secret"}
        self.files = [("报告.pdf", "file"), ("图.png", "image"), ("音乐.mp3", "audio"), ("短片.mov", "video")]
        self.data = [bytes([0, 255, i]) for i in range(4)]
        self.job = {"kind": "new", "id": str(uuid.uuid4()), "prompt": "整理",
                    "inputs": [{"name": name, "kind": kind, "sha256": hashlib.sha256(data).hexdigest(),
                                "size": len(data), "url": "https://invalid.test"} for (name, kind), data
                               in zip(self.files, self.data)]}
        for target in ["task_inputs.build_opener", "projects.load", "projects.match", "media_log.log",
                       "codex_hook_agent.request_json", "codex_app_server.run_turn", "webhook_notify.post_json"]:
            mock = patch(target)
            setattr(self, target.split(".")[-1], mock.start())
            self.addCleanup(mock.stop)
        self.match.return_value = self.route
        self.build_opener.return_value.open.side_effect = self.read

    def read(self, request, timeout):
        index = int(request.full_url.split("/")[-1])
        self.assertEqual(request.full_url, "https://example.test/notifications/v1/agent/jobs/"
                         + self.job["id"] + "/inputs/" + str(index))
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")
        self.assertEqual(json.loads(request.data), {"project_binding": self.route["binding"]})
        response = io.BytesIO(self.data[index])
        response.status = 200
        return response

    def execute(self):
        agent.execute_project(Path.cwd(), self.route, self.job)

    def test_download_all_before_turn_and_remove_afterwards(self):
        paths = []

        def run(command, cwd, message, session, version, images, **kwargs):
            self.assertTrue(message.startswith("整理\n"))
            metadata = json.loads(message.splitlines()[-1])
            self.assertEqual([(f["name"], f["kind"]) for f in metadata], self.files)
            paths.extend(Path(f["path"]) for f in metadata)
            self.assertEqual([p.read_bytes() for p in paths], self.data)
            self.assertEqual(images, [str(paths[1])])
            return "session", "ok"

        self.run_turn.side_effect = run
        self.execute()
        self.run_turn.assert_called_once()
        self.assertFalse(paths[0].parent.exists())
        self.request_json.assert_not_called()
        self.post_json.assert_called_once()

    def test_download_consumes_the_same_execution_budget(self):
        now = [1000.0]

        def slow_read(request, timeout):
            now[0] += 60
            return self.read(request, timeout)

        self.build_opener.return_value.open.side_effect = slow_read
        self.run_turn.return_value = ("session", "done")
        with patch("time.monotonic", side_effect=lambda: now[0]):
            self.execute()
        self.assertEqual(self.run_turn.call_args.kwargs["timeout"], 3540 - 240)
        self.post_json.assert_called_once()

    def test_no_turn_after_deadline(self):
        # Model a suspended computer waking up after file preparation.
        now = [1000.0]

        def match(*args):
            now[0] += 1800
            return self.route

        self.match.side_effect = match
        with patch("time.monotonic", side_effect=lambda: now[0]):
            self.execute()
        self.run_turn.assert_not_called()
        self.assertEqual(self.request_json.call_args.args[2]["failure_code"], "execution_timeout")

    def test_corrupt_or_truncated_last_input_never_runs_partial_task(self):
        for invalid in (b"bad", b"", b"longer"):
            self.data[3] = invalid
            self.execute()
            self.assertEqual(self.request_json.call_args.args[2]["failure_code"], "input_failed")
        self.assertEqual(self.request_json.call_count, 3)
        self.run_turn.assert_not_called()
        self.post_json.assert_not_called()

    def test_invalid_manifest_rejected_before_network(self):
        for change in ({"size": task_inputs.MAX_SIZE}, {"name": "../outside"}, {"name": "C:\\outside"},
                       {"kind": "link"}, {"size": True}, {"sha256": "bad"}):
            with patch.dict(self.job["inputs"][1], change):
                self.execute()
        self.build_opener.assert_not_called()
        self.run_turn.assert_not_called()
        self.assertEqual(self.request_json.call_count, 6)

    def test_revoked_during_download(self):
        self.match.side_effect = [self.route, None]
        self.execute()
        self.run_turn.assert_not_called()
        self.assertEqual(self.request_json.call_args.args[2]["failure_code"], "project_changed")
