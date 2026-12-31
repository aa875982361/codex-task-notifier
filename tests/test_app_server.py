import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import codex_app_server as server


def message(text, phase="final_answer", thread="thread", turn="turn"):
    return {"method": "item/completed", "params": {
        "threadId": thread, "turnId": turn, "item": {"type": "agentMessage", "phase": phase, "text": text},
    }}


def completed(status="completed", turn="turn"):
    return {"method": "turn/completed", "params": {
        "threadId": "thread", "turn": {"id": turn, "status": status},
    }}


class AppServerTests(unittest.TestCase):
    def setUp(self):
        self.cwd = Path.cwd()
        socket = patch.object(server.desktop_sync, "control_socket", return_value=None)
        self.socket = socket.start()
        self.addCleanup(socket.stop)
        auto = patch.object(server.desktop_sync, "auto_open_enabled", return_value=True)
        self.auto = auto.start()
        self.addCleanup(auto.stop)
        self.lifecycle = Mock()
        link = patch.object(server.desktop_sync, "open_thread", self.lifecycle.open)
        link.start()
        self.addCleanup(link.stop)
        self.prompt = '--测试 "$(echo hi)"\n第二行'
        self.responses = [
            {"id": 1, "result": {}},
            {"method": "thread/started", "params": {}},
            {"id": 2, "result": {"thread": {"id": "thread"}, "cwd": str(self.cwd)}},
            {"id": 3, "result": {"turn": {"id": "turn"}}},
        ]

    def execute(self, events, session=None, images=()):
        with patch("subprocess.Popen") as popen:
            process = popen.return_value.__enter__.return_value
            process.communicate.side_effect = self.lifecycle.communicate
            self.lifecycle.exit.return_value = False
            popen.return_value.__exit__.side_effect = self.lifecycle.exit
            process.stdin = io.StringIO()
            responses = self.responses.copy()
            if not session:
                responses.insert(1, {"id": 10, "error": {"code": -32601}})
                responses.insert(-1, {"id": 4, "result": {}})
            process.stdout = io.StringIO("".join(json.dumps(e) + "\n" for e in responses + events))
            try:
                return server.run_turn(["codex"], self.cwd, self.prompt, session, "test", images=images)
            finally:
                self.launch = popen.call_args
                self.requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]

    def test_persistent_user_thread_and_scoped_final_answer(self):
        with patch.dict(os.environ, CODEX_NOTIFY_WEBHOOK_URL="private", CODEX_REMOTE_RESUME_REQUEST_ID="old",
                        CODEX_THREAD_ID="parent"):
            result = self.execute([
                message("进度", "commentary"), message("结果"), message("其他", thread="other"),
                message("别的回合", turn="other"), completed("failed", "other"), completed(),
            ])
        self.assertEqual(result, ("thread", "结果"))
        self.assertEqual(self.launch.args[0], ["codex", "app-server", "--disable", "hooks"])
        self.assertEqual(self.launch.kwargs["cwd"], str(self.cwd))
        for name in ("CODEX_NOTIFY_WEBHOOK_URL", "CODEX_REMOTE_RESUME_REQUEST_ID", "CODEX_THREAD_ID"):
            self.assertNotIn(name, self.launch.kwargs["env"])
        self.assertEqual([r["method"] for r in self.requests],
                         ["initialize", "initialized", "project/list", "thread/start", "thread/name/set", "turn/start"])
        self.assertEqual(self.requests[4]["params"]["name"], self.prompt.splitlines()[0])
        self.assertEqual(self.requests[3]["params"], {
            "cwd": str(self.cwd), "sandbox": "workspace-write", "approvalPolicy": "never",
            "threadSource": "user", "ephemeral": False,
        })
        self.assertEqual(self.requests[-1]["params"], {
            "threadId": "thread", "input": [{"type": "text", "text": self.prompt}],
        })

    def test_mobile_image_is_a_local_image_input(self):
        self.execute([message("done"), completed()], images=["/tmp/mobile.png"])
        self.assertEqual(self.requests[-1]["params"]["input"], [
            {"type": "text", "text": self.prompt}, {"type": "localImage", "path": "/tmp/mobile.png"},
        ])

    def test_resume_same_thread_with_legacy_message_phase(self):
        self.assertEqual(self.execute([message("done", None), completed()], "thread"), ("thread", "done"))
        self.assertEqual(self.requests[2]["method"], "thread/resume")
        self.assertEqual(self.requests[2]["params"]["threadId"], "thread")
        self.lifecycle.open.assert_not_called()

    def test_private_thread_is_opened_only_after_process_exit(self):
        user = {"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn",
                "item": {"type": "userMessage"}}}
        self.assertEqual(self.execute([user, user, message("ok"), completed()]), ("thread", "ok"))
        self.assertEqual([c[0] for c in self.lifecycle.mock_calls], ["communicate", "exit", "open"])
        self.lifecycle.open.assert_called_once_with("thread")

    def test_auto_open_uses_owned_process_even_if_daemon_is_available(self):
        self.socket.return_value = Path("/example")
        with patch.object(server, "_connect") as connect:
            self.assertEqual(self.execute([message("ok"), completed()]), ("thread", "ok"))
        connect.assert_not_called()
        self.assertEqual([c[0] for c in self.lifecycle.mock_calls], ["communicate", "exit", "open"])
        self.lifecycle.open.assert_called_once_with("thread")

    def test_disabled_auto_open_stays_disabled_on_shared_connection_failure(self):
        self.auto.return_value = False
        self.socket.return_value = Path("/example")
        with patch.object(server, "_connect", side_effect=ConnectionError()) as connect, patch("sys.stderr"):
            self.assertEqual(self.execute([message("ok"), completed()]), ("thread", "ok"))
        connect.assert_called_once()
        self.lifecycle.open.assert_not_called()

    def test_uncertain_process_shutdown_preserves_answer_without_opening(self):
        self.lifecycle.communicate.side_effect = subprocess.TimeoutExpired("codex", 5)
        self.assertEqual(self.execute([message("ok"), completed()]), ("thread", "ok"))
        self.lifecycle.open.assert_not_called()

    def test_final_answer_in_turn_summary(self):
        event = completed()
        event["params"]["turn"]["items"] = [message("done")["params"]["item"]]
        self.assertEqual(self.execute([event]), ("thread", "done"))
        self.lifecycle.open.assert_called_once_with("thread")

    def test_wrong_session_or_folder_never_receives_prompt(self):
        for session, cwd in [("wrong", self.cwd), ("thread", self.cwd.parent)]:
            self.responses[2]["result"]["cwd"] = str(cwd)
            with self.assertRaises(server.TurnError) as error:
                self.execute([], session)
            self.assertEqual(error.exception.code, "wrong_session")
            self.assertEqual(self.requests[-1]["method"], "thread/resume")

    def test_failure_interruption_disconnect_and_commentary_are_not_final_answers(self):
        for events in ([message("progress", "commentary"), completed()],
                       [message("partial", "partial_answer"), completed()],
                       [message("error"), completed("failed")], [message("answer"), completed("interrupted")],
                       [message("disconnected")], [{"id": 10, "method": "item/commandExecution/requestApproval"}]):
            with self.subTest(events=events), self.assertRaises(server.TurnError):
                self.execute(events)
        self.lifecycle.open.assert_not_called()

    def test_rpc_errors_do_not_disclose_request_data(self):
        self.responses[2] = {"id": 2, "error": {"message": self.prompt}}
        with self.assertRaises(server.TurnError) as error:
            self.execute([])
        self.assertNotIn(self.prompt, str(error.exception))
        self.assertEqual(self.requests[-1]["method"], "thread/start")

    def test_timeout_terminates_stalled_process(self):
        with self.assertRaises(server.TurnError) as error:
            server.run_turn([sys.executable, "-c", "import time; time.sleep(20)"],
                            self.cwd, self.prompt, None, "test", timeout=0.2)
        self.assertEqual(error.exception.code, "execution_timeout")
        self.lifecycle.open.assert_not_called()
