import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import projects
import codex_hook_agent as agent
import webhook_notify as webhook


class ProjectTests(unittest.TestCase):
    def setUp(self):
        check = patch("hook_health.check")
        check.start()
        self.addCleanup(check.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.shop = self.home / "商城 项目"
        self.child = self.shop / "child"
        self.child.mkdir(parents=True)
        env = patch.dict(os.environ, HOME=str(self.home), CODEX_NOTIFY_WEBHOOK_URL="https://example.test/hooks/codex/owner")
        env.start()
        self.addCleanup(env.stop)
        self.bind(self.shop, "alice")

    def bind(self, folder, token, *args, check=True):
        return subprocess.run([sys.executable, str(SCRIPTS / "projects.py"), "bind", str(folder), *args],
                              input=f'CODEX_PROJECT_WEBHOOK_URL="https://example.test/hooks/codex/{token}"',
                              text=True, capture_output=True, check=check)

    def deliver(self, cwd, kind="Stop"):
        event = {"hook_event_name": kind, "cwd": str(cwd), "session_id": "thread", "turn_id": "1",
                 "last_assistant_message": "机密", "prompt": "机密"}
        with patch.object(webhook, "post_json") as post, patch("json.load", return_value=event), patch.object(webhook, "hook_result"):
            webhook.main()
            return post.call_args

    def test_longest_real_directory_wins_and_default_is_unchanged(self):
        self.assertTrue(self.deliver(self.child).args[0].endswith("/alice"))
        self.bind(self.child, "bob")
        alias = self.home / "alias"
        alias.symlink_to(self.child, target_is_directory=True)
        self.assertTrue(self.deliver(alias).args[0].endswith("/bob"))
        self.assertTrue(self.deliver(self.shop).args[0].endswith("/alice"))
        self.assertTrue(self.deliver(str(self.shop) + "2").args[0].endswith("/owner"))
        activity = self.deliver(self.child, "UserPromptSubmit")
        self.assertTrue(activity.args[0].endswith("/bob"))
        self.assertNotIn("机密", str(activity.args[1]))

    def test_rebind_privacy_and_no_fallback_for_bad_config(self):
        self.assertNotEqual(self.bind(self.child, "alice", check=False).returncode, 0)
        self.assertNotEqual(self.bind(self.shop, "bob", check=False).returncode, 0)
        self.bind(self.shop, "bob/private", "--replace")
        private = self.deliver(self.shop)
        self.assertTrue(private.args[1]["privacy_mode"])
        self.assertNotIn("机密", str(private.args[1]))
        self.assertNotIn("cwd", private.args[1])
        self.assertEqual(projects.registry().stat().st_mode & 0o077, 0)
        projects.registry().write_text("{")
        with patch.object(webhook, "log_delivery"), patch("sys.stderr"):
            self.assertIsNone(self.deliver(self.shop))

    def test_notify_only_never_polls_and_unbind_restores_default(self):
        subprocess.run([sys.executable, str(SCRIPTS / "projects.py"), "bind", str(self.shop), "--replace"],
                       input='CODEX_PROJECT_NOTIFY_URL="https://example.test/hooks/codex/bob"',
                       text=True, capture_output=True, check=True)
        self.assertFalse(projects.load()[self.shop]["remote"])
        with patch.object(agent, "acquire_single_instance_lock", return_value=True), \
                patch.object(agent, "codex_version", return_value="test"), \
                patch.object(agent, "poll", return_value=403) as poll:
            self.assertEqual(agent.main(), 2)
            poll.assert_called_once()
            self.assertEqual(poll.call_args.args[1], "owner")
        subprocess.run([sys.executable, str(SCRIPTS / "projects.py"), "unbind", str(self.shop)],
                       capture_output=True, check=True)
        self.assertFalse(projects.registry().exists())
        self.assertTrue(self.deliver(self.child).args[0].endswith("/owner"))

    @patch.object(agent, "request_json")
    @patch.object(webhook, "post_json")
    @patch.object(agent.codex_app_server, "run_turn", return_value=("thread", "answer"))
    def test_project_execution_ignores_injected_root_and_checks_resume(self, run, post, request):
        route = projects.load()[self.shop]
        job = {"id": "job", "kind": "new", "prompt": "$(echo hi)", "cwd": str(self.home), "session_id": "injected"}
        agent.execute_project(self.shop, route, job)
        self.assertEqual(run.call_args.args[1:4], (self.shop, job["prompt"], None))
        self.assertEqual(post.call_args.kwargs["request_id"], "job")
        self.assertEqual(post.call_args.args[1]["task"]["session_id"], "thread")
        agent.execute_project(self.shop, route, dict(job, kind="resume", session_id="thread"))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(request.call_args.args[2]["failure_code"], "project_changed")
        agent.execute_project(self.shop, route, dict(job, kind="resume", cwd=str(self.child), session_id="thread"))
        self.assertEqual(run.call_args.args[1:4], (self.child, job["prompt"], "thread"))
        self.assertEqual(post.call_count, 2)

    @patch.object(agent, "request_json")
    @patch.object(webhook, "post_json")
    @patch.object(agent.codex_app_server, "run_turn", side_effect=agent.codex_app_server.TurnError("中断"))
    def test_failed_project_turn_is_not_retried_or_delivered(self, run, post, request):
        route = projects.load()[self.shop]
        agent.execute_project(self.shop, route, {"id": "job", "kind": "new", "prompt": "private"})
        run.assert_called_once()
        post.assert_not_called()
        self.assertEqual(request.call_args.args[2], {
            "project_binding": route["binding"], "failure_code": "codex_failed", "failure_message": "中断",
        })

    def test_qr_waits_for_phone_and_retains_other_projects(self):
        import pair_project
        token = "q" * 43
        response = {"qr": "data:image/png;base64,aW1hZ2U=", "token": token, "expires_in": 300, "mode": "remote", "scope": "project"}
        with patch.object(pair_project, "post", side_effect=[response, None, {"privacy_mode": False, "remote_control_enabled": True}]) as post, \
                patch.object(pair_project, "start_agent") as agent_start, patch.object(pair_project.time, "sleep"), \
                patch("sys.argv", ["projects.py", "qr", str(self.child), "--mode", "remote", "--no-open"]), patch("builtins.print"):
            projects.main()
            self.assertEqual(post.call_args_list[0].args[1], {"name": "child", "mode": "remote", "scope": "project"})
            self.assertEqual(post.call_args.args[2], token)
            agent_start.assert_called_once()
        routes = projects.load()
        self.assertIn(self.shop, routes)
        self.assertTrue(routes[self.child]["remote"])
        self.assertTrue(routes[self.child]["webhook"].endswith("/" + token))
        self.assertFalse(list(projects.registry().parent.glob("codex-pair-*.png")))

    def test_expired_qr_does_not_replace_previous_binding(self):
        import pair_project
        before = projects.load()
        with patch.object(pair_project, "post", return_value={"token": "q" * 43, "qr": "data:image/png;base64,aW1hZ2U=", "expires_in": 0, "mode": "remote", "scope": "project"}), \
                patch("sys.argv", ["projects.py", "qr", str(self.shop), "--replace", "--mode", "remote", "--no-open"]), patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "过期"):
                projects.main()
        self.assertEqual(projects.load(), before)

    def test_noninteractive_qr_requires_an_explicit_choice(self):
        import pair_project
        with patch.object(pair_project, "post") as post, patch("sys.stdin.isatty", return_value=False), \
                patch("sys.argv", ["projects.py", "qr", str(self.child)]):
            with self.assertRaisesRegex(ValueError, "选择"):
                projects.main()
            post.assert_not_called()

    def test_desktop_choices_and_mismatched_confirmation(self):
        import pair_project
        for i, mode in enumerate(["remote", "notify", "private"], 1):
            with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value=str(i)), patch("builtins.print"):
                self.assertEqual(pair_project.choose_mode(), mode)
        response = {"qr": "data:image/png;base64,aW1hZ2U=", "token": "z" * 43, "expires_in": 300, "mode": "private", "scope": "project"}
        with patch.object(pair_project, "post", side_effect=[response, {"privacy_mode": False, "remote_control_enabled": True}]), \
                patch.object(pair_project.time, "sleep"), patch("builtins.print"), \
                patch("sys.argv", ["projects.py", "qr", str(self.child), "--mode", "private", "--no-open"]):
            with self.assertRaisesRegex(ValueError, "不一致"):
                projects.main()
        self.assertNotIn(self.child, projects.load())

    def test_machine_qr_preserves_projects_and_does_not_enable_remote(self):
        import pair_project
        before = projects.load()
        path = self.home / ".codex" / "codex-task-notifier.url"
        with patch.dict(os.environ, CODEX_NOTIFY_WEBHOOK_URL="", CODEX_NOTIFY_URL_FILE=""), \
                patch.object(webhook, "DEFAULT_URL_FILE", path), patch("builtins.print"), \
                patch.object(pair_project, "invite", return_value=("https://example.test/hooks/codex/default/private", False)) as invite, \
                patch.object(pair_project, "start_agent") as start, \
                patch("sys.argv", ["projects.py", "qr", "--machine", "--mode", "private", "--no-open"]):
            projects.main()
            invite.assert_called_once_with(None, pair_project.DEFAULT_API, "private", False, machine=True)
            self.assertTrue(webhook.configured_url().endswith("/private"))
            start.assert_not_called()
            with self.assertRaisesRegex(ValueError, "已有默认连接"):
                projects.main()
        self.assertEqual(projects.load(), before)
