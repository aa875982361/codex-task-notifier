import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import codex_app_server as server
import desktop_sync as desktop
import start_sidebar as launcher


class SidebarTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name).resolve()
        for context in (patch("hook_health.check"), patch.object(desktop, "setting", return_value=self.cwd / "open"),
                        patch.dict(os.environ, CODEX_HOME=str(self.cwd), CODEX_CLI_PATH="",
                                   CODEX_APP_SERVER_FORCE_CLI="0")):
            context.start()
            self.addCleanup(context.stop)

    @patch.object(desktop, "open_thread")
    @patch.object(desktop, "control_socket", return_value=Path("/example"))
    @patch.object(server, "_connect")
    @patch("subprocess.Popen")
    def test_unix_defaults_to_shared_without_opening(self, launch, connect, socket, opened):
        for system in ("darwin", "linux"):
            with self.subTest(system=system), patch.object(sys, "platform", system), patch.object(os, "name", "posix"):
                client = Mock()
                connect.return_value = client
                client.request.side_effect = [None, {"thread": {"id": "t"}, "cwd": str(self.cwd),
                    "sandbox": {"type": "workspaceWrite"}, "approvalPolicy": "never"}, {}, {"turn": {"id": "turn"}}]
                client.receive.side_effect = [
                    {"method": "item/completed", "params": {"threadId": "t", "turnId": "turn",
                        "item": {"type": "userMessage"}}},
                    {"method": "turn/completed", "params": {"threadId": "t", "turn": {"id": "turn",
                        "status": "completed", "items": [{"type": "agentMessage", "text": "ok"}]}}},
                ]
                self.assertEqual(server.run_turn(["codex"], self.cwd, "标题", None, "test"), ("t", "ok"))
                self.assertEqual([c.args[1] for c in client.request.call_args_list],
                                 ["project/list", "thread/start", "thread/name/set", "turn/start"])
                client.transport.close.assert_called_once()
                opened.assert_not_called()
                launch.assert_not_called()

    @patch("subprocess.run")
    @patch.object(server, "_connect")
    def test_launcher_checks_service_and_reuses_existing_daemon(self, connect, run):
        path = desktop.socket_path()
        with patch.object(desktop, "control_socket", side_effect=[None, path, path]):
            launcher.ensure_service("codex")
            launcher.ensure_service("codex")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["codex", "app-server", "daemon", "start"])
        self.assertEqual(connect.return_value.transport.close.call_count, 2)

    @patch("subprocess.run")
    def test_launcher_rejects_untrusted_socket(self, run):
        path = desktop.socket_path()
        path.parent.mkdir()
        path.touch()
        with self.assertRaises(RuntimeError):
            launcher.ensure_service("codex")
        run.assert_not_called()

    @patch.object(sys, "platform", "darwin")
    @patch("subprocess.check_output")
    @patch.object(launcher, "ensure_service")
    @patch("os.execvpe")
    def test_mac_does_not_restart_desktop_or_open_thread(self, execute, ensure, processes):
        app = self.cwd / "Example.app"
        app.mkdir()
        processes.return_value = str(app / "Contents/MacOS/Example")
        with self.assertRaises(RuntimeError):
            launcher.main(str(app))
        ensure.assert_not_called()
        execute.assert_not_called()
        processes.return_value = ""
        with patch.dict(sys.modules, websocket=Mock()):
            launcher.main(str(app))
        self.assertEqual(execute.call_args.args[1],
                         ["/usr/bin/open", "--env", "CODEX_APP_SERVER_USE_LOCAL_DAEMON=1", "-a", str(app)])

    @patch.object(sys, "platform", "linux")
    @patch("shutil.which", return_value="/opt/Codex Desktop/desktop")
    @patch.object(launcher, "ensure_service")
    @patch("os.execvpe")
    def test_linux_sets_shared_mode_only_for_launched_app(self, execute, ensure, which):
        with patch.dict(sys.modules, websocket=Mock()), patch.dict(os.environ, CODEX_APP_SERVER_USE_LOCAL_DAEMON="0"):
            launcher.main("/opt/Codex Desktop/desktop")
            self.assertEqual(os.environ["CODEX_APP_SERVER_USE_LOCAL_DAEMON"], "0")
        self.assertEqual(execute.call_args.args[1], [which.return_value])
        self.assertEqual(execute.call_args.args[2]["CODEX_APP_SERVER_USE_LOCAL_DAEMON"], "1")
