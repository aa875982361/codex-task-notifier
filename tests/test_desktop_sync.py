import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_guard
import codex_app_server as server
import codex_hook_agent as agent
import desktop_sync as desktop
import projects


class DesktopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name).resolve()
        settings = patch.object(desktop, "setting", return_value=self.cwd / "open")
        settings.start()
        self.addCleanup(settings.stop)

    @patch("subprocess.Popen")
    def test_local_switch_and_safe_links(self, launch):
        tid = str(uuid.uuid4())
        for option in (None, "off", "on"):
            if option is not None:
                with patch("sys.argv", ["projects", "auto-open", option]), patch("builtins.print"):
                    projects.main()
            with self.subTest(option=option), patch.object(os, "startfile", create=True) as start:
                launch.reset_mock()
                desktop.open_thread(tid + "?extra")
                desktop.open_thread(tid)
                handler = start if os.name == "nt" else launch
                if option == "off" or (option is None and sys.platform in ("darwin", "linux")):
                    handler.assert_not_called()
                else:
                    handler.assert_called_once()
                    args = handler.call_args.args[0]
                    self.assertEqual(args if os.name == "nt" else args[-1], "codex://threads/" + tid)

    def test_windows_drive_extended_and_unc_paths(self):
        self.assertEqual(desktop.windows_path("c:/work/shop/../demo/"), r"C:\work\demo")
        self.assertEqual(desktop.windows_path(r"\\?\c:\work\商城"), r"C:\work\商城")
        self.assertEqual(desktop.windows_path(r"\\?\UNC\srv\dir\proj"), r"\\srv\dir\proj")

    def test_windows_private_link_default_and_explicit_opt_out(self):
        tid = str(uuid.uuid4())
        path = desktop.setting()
        with patch.object(os, "name", "nt"), patch.object(os, "startfile", create=True) as start:
            desktop.open_thread(tid + "?extra")
            start.assert_not_called()
            desktop.open_thread(tid)
            start.assert_called_once_with("codex://threads/" + tid)
            start.reset_mock()
            for value in ("off", "", "invalid"):
                path.write_text(value, encoding="utf-8")
                desktop.open_thread(tid)
            start.assert_not_called()
            path.write_text("on", encoding="utf-8")
            start.side_effect = OSError("no protocol handler")
            with patch("sys.stderr"):
                desktop.open_thread(tid)
            start.assert_called_once_with("codex://threads/" + tid)

    def test_existing_exact_project_only(self):
        root = {"id": "shop", "roots": [{"path": str(self.cwd)}]}
        first = {"data": [{"id": "outer", "roots": [{"path": str(self.cwd.parent)}]}], "nextCursor": "n"}
        request = Mock(side_effect=[first, {"data": [root]}])
        self.assertEqual(desktop.project_id(request, self.cwd), "shop")
        self.assertIsNone(desktop.project_id(Mock(return_value={"data": [root, dict(root, id="dup")]}), self.cwd))
        self.assertIsNone(desktop.project_id(Mock(return_value=None), self.cwd))

    def test_native_project_name_and_link_only_for_new_threads(self):
        tid = str(uuid.uuid4())
        thread = {"id": tid, "projectId": "shop"}
        client = Mock()
        client.request.side_effect = [
            {"data": [{"id": "shop", "roots": [{"path": str(self.cwd)}]}]},
            {"thread": thread, "cwd": str(self.cwd), "sandbox": {"type": "workspaceWrite"},
             "approvalPolicy": "never"}, None, {"turn": {"id": "turn"}},
        ]
        with patch.object(desktop, "open_thread") as opened:
            ids = server._run_turn(client, self.cwd, " 新任务  一\n正文", None, Mock())
            self.assertEqual(ids, (tid, "turn"))
            opened.assert_not_called()
            user = {"method": "item/completed", "params": {"threadId": tid, "turnId": "turn",
                    "item": {"type": "userMessage"}}}
            done = {"method": "turn/completed", "params": {"threadId": tid, "turn": {
                "id": "turn", "status": "completed", "items": [{"type": "agentMessage", "text": "ok"}]}}}
            client.receive.side_effect = [user, done]
            self.assertEqual(server._wait(client, *ids, Mock()), (tid, "ok"))
            opened.assert_not_called()
        calls = client.request.call_args_list
        self.assertEqual(calls[1].args[2]["projectId"], "shop")
        self.assertEqual(calls[2].args[2]["name"], "新任务 一")
        client.request.side_effect = [{"data": [{"id": "bad", "roots": [{"path": str(self.cwd)}]}]},
                                      {"thread": thread, "cwd": str(self.cwd)}]
        with self.assertRaises(server.TurnError):
            server._run_turn(client, self.cwd, "任务", None, Mock())
        self.assertEqual(client.request.call_args.args[1], "thread/start")

    @patch.object(desktop, "control_socket", return_value=Path("/example"))
    @patch.object(server, "_connect")
    @patch("subprocess.Popen")
    def test_shared_disconnect_recovers_exact_turn_without_duplicate(self, launch, connect, socket):
        desktop.setting().write_text("off", encoding="utf-8")
        client, restored = Mock(), Mock()
        connect.side_effect = [client, restored]
        client.request.side_effect = [None, {"thread": {"id": "thread"}, "cwd": str(self.cwd),
            "sandbox": {"type": "workspaceWrite"}, "approvalPolicy": "never"}, {}, {"turn": {"id": "turn"}}]
        client.receive.side_effect = ConnectionError()
        restored.request.return_value = {"data": [{"id": "other", "status": "failed"},
            {"id": "turn", "status": "completed", "items": [{"type": "agentMessage", "text": "ok"}]}]}
        stages = []
        with patch("time.sleep"), patch.object(desktop, "open_thread") as opened:
            result = server.run_turn(["codex"], self.cwd, "任务", None, "test", progress=stages.append)
        opened.assert_not_called()
        self.assertEqual(result, ("thread", "ok"))
        self.assertEqual(stages, ["thinking", "reconnecting"])
        self.assertEqual(restored.request.call_args.args[1], "thread/turns/list")
        self.assertEqual([c.args[1] for c in client.request.call_args_list].count("turn/start"), 1)
        self.assertFalse(client.request.call_args_list[1].args[2]["config"]["features.hooks"])
        launch.assert_not_called()

    @patch.object(desktop, "control_socket", return_value=Path("/example"))
    @patch.object(server, "_connect")
    @patch.object(desktop, "open_thread")
    def test_shared_resume_does_not_open_even_when_enabled(self, opened, connect, socket):
        tid = str(uuid.uuid4())
        client = connect.return_value
        thread = {"id": tid, "cwd": str(self.cwd)}
        client.request.side_effect = [{"thread": thread}, {"thread": thread, "cwd": str(self.cwd),
            "sandbox": {"type": "workspaceWrite"}, "approvalPolicy": "never"}, {"turn": {"id": "turn"}}]
        user = {"method": "item/completed", "params": {"threadId": tid, "turnId": "turn",
                "item": {"type": "userMessage"}}}
        done = {"method": "turn/completed", "params": {"threadId": tid, "turn": {
            "id": "turn", "status": "completed", "items": [{"type": "agentMessage", "text": "ok"}]}}}
        client.receive.side_effect = [user, done]
        self.assertEqual(server.run_turn(["codex"], self.cwd, "续聊", tid, "test"), (tid, "ok"))
        client.transport.close.assert_called_once()
        opened.assert_not_called()

    @patch.object(agent, "request_json", return_value=(200, {"project_mode": True}))
    def test_progress_only_on_original_project_heartbeat(self, request):
        route = {"binding": "binding"}
        worker = agent.ProjectWorker(self.cwd, route, {"id": "job", "prompt": "private"})
        worker.set_phase("working")
        with patch.object(worker, "is_alive", return_value=True):
            for binding in ("binding", "changed"):
                agent.poll("base", "token", {}, self.cwd, {"binding": binding}, {self.cwd: worker})
                body = request.call_args.args[2]
                if binding == "binding":
                    self.assertEqual(body["progress"], {"job_id": "job", "phase": "working", "elapsed_seconds": 0})
                else:
                    self.assertNotIn("progress", body)
        self.assertEqual(request.call_count, 2)

    @patch("time.sleep")
    @patch("subprocess.call", side_effect=[1, 75, 0])
    def test_guard_recovers_and_respects_clean_exit(self, call, sleep):
        self.assertEqual(agent_guard.supervise(), 0)
        self.assertEqual(call.call_count, 3)

    @patch("time.sleep")
    def test_upgrade_drains_older_version_and_ignores_duplicate_launcher(self, sleep):
        with patch.object(Path, "home", return_value=self.cwd):
            directory = self.cwd / ".codex"
            directory.mkdir()
            active = directory / "codex-task-notifier-agent.version"
            active.write_text(f"{os.getpid()} {agent.AGENT_VERSION}")
            with patch.object(agent, "acquire_single_instance_lock", return_value=None):
                self.assertIsNone(agent.acquire_or_upgrade())
                sleep.assert_not_called()
            with patch.object(agent, "AGENT_VERSION", "99.0.0"), \
                    patch.object(agent, "acquire_single_instance_lock", side_effect=[None, True]):
                self.assertTrue(agent.acquire_or_upgrade())
                self.assertTrue(agent.waiting_for_handoff())
                self.assertTrue(active.read_text().endswith(" 99.0.0"))

    @patch.object(agent, "request_json", return_value=(200, {"project_mode": True}))
    def test_upgrade_never_claims_another_job(self, call):
        agent.poll("base", "token", {}, self.cwd, {"binding": "a"}, {}, draining=True)
        call.assert_called_once()
        self.assertEqual(call.call_args.args[0], "base/heartbeat")

    @patch.object(desktop, "control_socket", return_value=Path("/example"))
    @patch.object(server, "_connect")
    @patch("subprocess.Popen")
    def test_shared_turn_start_disconnect_does_not_launch_second_execution(self, launch, connect, socket):
        desktop.setting().write_text("off", encoding="utf-8")
        client = connect.return_value
        client.request.side_effect = [None, {"thread": {"id": "t"}, "cwd": str(self.cwd),
            "sandbox": {"type": "workspaceWrite"}, "approvalPolicy": "never"}, None, ConnectionError()]
        with self.assertRaises(server.TurnError):
            server.run_turn(["codex"], self.cwd, "任务", None, "test")
        launch.assert_not_called()
        self.assertEqual(client.request.call_args.args[1], "turn/start")

    def test_progress_only_uses_matching_turn_and_known_tool_types(self):
        def event(method, turn):
            return {"method": method, "params": {"threadId": "t", "turnId": turn,
                    "item": {"type": "commandExecution", "command": "private"}}}
        client = Mock()
        client.receive.side_effect = [
            event("item/started", "other"), event("item/started", "mine"), event("item/completed", "mine"),
            {"method": "turn/completed", "params": {"threadId": "t", "turn": {"id": "mine",
                "status": "completed", "items": [{"type": "agentMessage", "text": "ok"}]}}},
        ]
        phases = []
        with patch.object(desktop, "open_thread") as opened:
            self.assertEqual(server._wait(client, "t", "mine", phases.append), ("t", "ok"))
            opened.assert_not_called()
        self.assertEqual(phases, ["working", "thinking"])
