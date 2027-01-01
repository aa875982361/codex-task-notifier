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
        job = {"id": "job", "kind": "new", "prompt": "$(echo hi)", "cwd": str(self.home),
               "session_id": "injected", "permission": "full-access"}
        agent.execute_project(self.shop, route, job)
        self.assertEqual(run.call_args.kwargs["permission"], "custom")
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

    @patch.object(agent, "request_json")
    @patch.object(webhook, "post_json")
    @patch.object(agent.codex_app_server, "run_turn")
    def test_unbind_while_waiting_prevents_submission(self, run, post, request):
        route = projects.load()[self.shop]

        def waiting(*args, **kwargs):
            kwargs["progress"]("reconnecting")
            projects.save({})
            kwargs["check_binding"]()
            self.fail("binding check should stop the turn")

        run.side_effect = waiting
        agent.execute_project(self.shop, route, {"id": "job", "kind": "resume",
                              "session_id": "thread", "prompt": "private"})
        post.assert_not_called()
        self.assertEqual(request.call_args.args[2]["failure_code"], "project_changed")
        log = (self.home / ".codex/logs/codex-task-media.jsonl").read_text()
        self.assertIn("reconnecting", log)
        self.assertIn("project_changed", log)
        self.assertNotIn("private", log)
        self.assertNotIn("alice", log)

    @patch.object(agent, "request_json")
    @patch.object(webhook, "post_json")
    @patch.object(agent.codex_app_server, "run_turn", return_value=("thread", "ok"))
    def test_change_permission_locally_without_rebinding(self, run, post, request):
        self.bind(self.child, "bob")
        before = projects.load()
        cmd = ["projects.py", "permission", str(self.shop)]
        with patch("sys.argv", ["projects.py", "permission"]), patch("sys.stdin.isatty", return_value=True), \
                patch("builtins.input", side_effect=["1", "2"]), patch("builtins.print"):
            projects.main()
        routes = projects.load()
        self.assertEqual(routes[self.child], before[self.child])
        self.assertEqual(routes[self.shop], dict(before[self.shop], permission="full-access"))
        with patch("sys.argv", ["projects.py", "list"]), patch("builtins.print") as show:
            projects.main()
            self.assertIn("完全访问", str(show.call_args_list))
            self.assertIn("自定义权限", str(show.call_args_list))
        for kind in ("new", "resume"):
            job = {"id": "job", "kind": kind, "session_id": "thread", "prompt": "hi", "permission": "custom"}
            agent.execute_project(self.shop, routes[self.shop], job)
            self.assertEqual(run.call_args.kwargs["permission"], "full-access")
        with patch("sys.argv", cmd + ["--permission", "custom"]), patch("builtins.print"):
            projects.main()
        self.assertEqual(projects.load()[self.shop], dict(before[self.shop], permission="custom"))
        agent.execute_project(self.shop, routes[self.shop], job)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(request.call_args.args[2]["failure_code"], "project_changed")
        self.assertEqual(post.call_count, 2)

    @patch.object(agent, "request_json")
    @patch.object(webhook, "post_json")
    @patch.object(agent.codex_app_server, "run_turn")
    def test_permission_change_during_execution_preserves_delivery(self, run, post, request):
        def finish(*args, **kwargs):
            kwargs["check_binding"]()
            routes = projects.load()
            routes[self.shop]["permission"] = "custom"
            projects.save(routes)
            return "thread", "answer"

        routes = projects.load()
        routes[self.shop]["permission"] = "full-access"
        projects.save(routes)
        run.side_effect = finish
        agent.execute_project(self.shop, routes[self.shop], {"id": "job", "kind": "new", "prompt": "hi"})
        post.assert_called_once()
        request.assert_not_called()

    def test_permission_rejects_wrong_scope_and_cancel_before_pairing(self):
        import pair_project
        before = projects.load()
        with patch.object(pair_project, "invite") as invite, patch("sys.stderr"), patch("builtins.print"):
            for args in (["qr", "--machine", "--mode", "remote"], ["qr", str(self.child), "--mode", "notify"],
                         ["restore", str(self.shop)], ["bind", str(self.shop)]):
                with patch("sys.argv", ["projects.py", *args, "--permission", "full-access"]), self.assertRaises(SystemExit):
                    projects.main()
            with patch("sys.argv", ["projects.py", "qr", str(self.child), "--mode", "remote"]), \
                    patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value=""), \
                    self.assertRaisesRegex(ValueError, "取消"):
                projects.main()
            invite.assert_not_called()
        self.assertEqual(projects.load(), before)
        with self.assertRaises(ValueError):
            projects.permission_of({"permission": True})

    def test_qr_waits_for_phone_and_retains_other_projects(self):
        import pair_project
        token = "q" * 43
        response = {"qr": "data:image/png;base64,aW1hZ2U=", "token": token, "expires_in": 300, "mode": "remote", "scope": "project"}
        with patch.object(pair_project, "post", side_effect=[response, None, {"privacy_mode": False, "remote_control_enabled": True}]) as post, \
                patch.object(pair_project, "start_agent") as agent_start, patch.object(pair_project.time, "sleep"), \
                patch("sys.argv", ["projects.py", "qr", str(self.child), "--mode", "remote", "--no-open"]), \
                patch("sys.stdin.isatty", return_value=False), patch("builtins.print"):
            projects.main()
            self.assertEqual(post.call_args_list[0].args[1], {"name": "child", "mode": "remote", "scope": "project"})
            self.assertEqual(post.call_args.args[2], token)
            agent_start.assert_called_once()
        routes = projects.load()
        self.assertIn(self.shop, routes)
        self.assertTrue(routes[self.child]["remote"])
        self.assertEqual(routes[self.child]["permission"], "custom")
        self.assertTrue(routes[self.child]["webhook"].endswith("/" + token))
        self.assertFalse(list(projects.registry().parent.glob("codex-pair-*.png")))

    def test_plain_qr_uses_old_protocol_without_node_and_requires_consent_to_downgrade(self):
        import pair_project
        routes = projects.load()
        routes[self.shop]["webhook"] = "codex+" + routes[self.shop]["webhook"]
        projects.save(routes)
        cmd = ["projects.py", "qr", str(self.shop), "--mode", "notify", "--no-open"]
        with patch.object(pair_project, "post") as post, patch.object(pair_project, "restore") as restore:
            for flags in (["--replace"], ["--no-encrypt"]):
                with patch("sys.argv", cmd + flags), self.assertRaisesRegex(ValueError, "--replace --no-encrypt"):
                    projects.main()
            with patch("sys.argv", cmd):
                projects.main()
            restore.assert_called_once()
            post.assert_not_called()
        self.assertNotEqual(self.bind(self.shop, "bob", "--replace", check=False).returncode, 0)
        self.assertEqual(projects.load(), routes)
        reply = {"qr": "data:image/png;base64,aW1hZ2U=", "token": "a" * 43,
                 "expires_in": 300, "mode": "notify", "scope": "project"}
        status = {"privacy_mode": False, "remote_control_enabled": False}
        with patch("sys.argv", cmd + ["--replace", "--no-encrypt"]), patch("builtins.print"), \
                patch.object(pair_project.time, "sleep"), patch("result_crypto.box", side_effect=AssertionError), \
                patch.object(pair_project, "post", side_effect=[reply, status]) as post:
            projects.main()
            self.assertEqual(post.call_args_list[0].args[1], {"mode": "notify", "scope": "project", "name": self.shop.name})
            self.assertTrue(projects.load()[self.shop]["webhook"].startswith("https://"))
            self.assertIn("机密", str(self.deliver(self.shop).args[1]))

    def test_machine_encryption_survives_old_replace_and_configure_commands(self):
        import pair_project
        path = self.home / ".codex" / "codex-task-notifier.url"
        url = "https://example.test/hooks/codex/default"
        path.write_text("codex+" + url)
        for command in [[sys.executable, str(SCRIPTS / "configure.py")], ["sh", str(SCRIPTS / "configure.sh")]]:
            if command[0] == "sh" and os.name == "nt":
                continue
            result = subprocess.run(command + [url], text=True, capture_output=True)
            self.assertIn("--no-encrypt", result.stderr)
            self.assertEqual(path.read_text(), "codex+" + url)
        cmd = ["projects.py", "qr", "--machine", "--mode", "notify", "--replace", "--no-open"]
        with patch.dict(os.environ, CODEX_NOTIFY_WEBHOOK_URL="", CODEX_NOTIFY_URL_FILE="", PLUGIN_DATA=""), \
                patch.object(webhook, "DEFAULT_URL_FILE", path), patch("builtins.print"), \
                patch.object(pair_project, "invite", return_value=(url + "2", False)) as invite:
            with patch("sys.argv", cmd), self.assertRaisesRegex(ValueError, "--no-encrypt"):
                projects.main()
            invite.assert_not_called()
            with patch("sys.argv", cmd + ["--no-encrypt"]):
                projects.main()
            invite.assert_called_once_with(None, pair_project.DEFAULT_API, "notify", False, machine=True)
            self.assertEqual(webhook.configured_url(), url + "2")

    def test_expired_qr_does_not_replace_previous_binding(self):
        import pair_project
        before = projects.load()
        with patch.object(pair_project, "post", return_value={"token": "q" * 43, "qr": "data:image/png;base64,aW1hZ2U=", "expires_in": 0, "mode": "remote", "scope": "project"}), \
                patch("sys.argv", ["projects.py", "qr", str(self.shop), "--replace", "--mode", "remote",
                                   "--permission", "full-access", "--no-open"]), patch("builtins.print"):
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

    def test_interactive_scope_then_mode_keeps_project_overrides(self):
        import pair_project
        path = projects.registry().parent / "codex-task-notifier.url"
        before = projects.load()
        url = "https://example.test/hooks/codex/"
        with patch.dict(os.environ, CODEX_NOTIFY_WEBHOOK_URL="", CODEX_NOTIFY_URL_FILE="", PLUGIN_DATA=""), \
                patch.object(webhook, "DEFAULT_URL_FILE", path), patch("builtins.print"), \
                patch("sys.stdin.isatty", return_value=True), patch("sys.argv", ["projects.py", "qr", "--no-open"]), \
                patch.object(pair_project, "invite", return_value=(url + "machine", False)) as invite:
            with patch("builtins.input", side_effect=["2", "2"]):
                projects.main()
            invite.assert_called_once_with(None, pair_project.DEFAULT_API, "notify", False, machine=True)
            self.assertEqual(projects.load(), before)
            self.assertEqual(self.deliver(self.child).args[0], url + "alice")
            self.assertEqual(self.deliver(self.home).args[0], url + "machine")
            invite.return_value = (url + "child", False)
            with patch("os.getcwd", return_value=str(self.child)), patch("builtins.input", side_effect=["1", "2"]):
                projects.main()
            invite.assert_called_with(self.child, pair_project.DEFAULT_API, "notify", False)
            self.assertEqual(self.deliver(self.child).args[0], url + "child")
            self.assertEqual(webhook.configured_url(), url + "machine")

    def test_scope_cancel_conflict_and_legacy_noninteractive_default(self):
        import pair_project
        cmd = ["projects.py", "qr", "--mode", "notify", "--no-open"]
        with patch.object(pair_project, "invite", return_value=("https://example.test/hooks/codex/local", False)) as invite, \
                patch("sys.argv", cmd), patch("builtins.print"), patch("builtins.input", return_value="") as ask:
            with patch("sys.stdin.isatty", return_value=True), self.assertRaisesRegex(ValueError, "取消"):
                projects.main()
            with patch("sys.argv", cmd + ["--machine", str(self.child)]), patch("sys.stderr"), self.assertRaises(SystemExit):
                projects.main()
            invite.assert_not_called()
            with patch("sys.stdin.isatty", return_value=False), patch("os.getcwd", return_value=str(self.child)):
                projects.main()
            ask.assert_called_once()
            invite.assert_called_once_with(self.child, pair_project.DEFAULT_API, "notify", False)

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

    def test_legacy_paste_cannot_replace_encryption_enabled_while_waiting(self):
        def pasted():
            routes = projects.load()
            routes[self.shop]["webhook"] = "codex+" + routes[self.shop]["webhook"]
            projects.save(routes)
            return 'CODEX_PROJECT_NOTIFY_URL="https://example.test/hooks/codex/plain"'

        with patch("sys.argv", ["projects.py", "bind", str(self.shop), "--replace"]), \
                patch("sys.stdin.isatty", return_value=False), patch("sys.stdin.readline", side_effect=pasted):
            with self.assertRaisesRegex(ValueError, "绑定发生变化"):
                projects.main()
        self.assertTrue(projects.load()[self.shop]["webhook"].startswith("codex+"))

    def test_legacy_paste_preserves_other_projects_added_while_waiting(self):
        def pasted():
            self.bind(self.child, "child")
            return 'CODEX_PROJECT_NOTIFY_URL="https://example.test/hooks/codex/plain"'

        with patch("sys.argv", ["projects.py", "bind", str(self.shop), "--replace"]), \
                patch("sys.stdin.isatty", return_value=False), patch("sys.stdin.readline", side_effect=pasted):
            projects.main()
        routes = projects.load()
        self.assertTrue(routes[self.shop]["webhook"].endswith("/plain"))
        self.assertIn(self.child, routes)

    def test_desktop_menu_offers_all_modes_before_generating_qr(self):
        import pair_project
        for number, mode, secure in [(1, "remote", False), (2, "notify", False), (3, "private", False),
                                     (4, "remote", True), (5, "notify", True)]:
            folder = self.child / str(number)
            folder.mkdir()
            url = ("codex+" if secure else "") + "https://example.test/hooks/codex/menu" + str(number)
            if mode == "private":
                url += "/private"
            with patch("sys.argv", ["projects.py", "qr", str(folder), "--no-open"]), \
                    patch("sys.stdin.isatty", return_value=True), patch("builtins.print"), \
                    patch("builtins.input", side_effect=[str(number), "2"] if mode == "remote" else [str(number)]), \
                    patch.object(pair_project, "start_agent"), \
                    patch.object(pair_project, "invite", return_value=(url, mode == "remote")) as invite:
                projects.main()
                self.assertEqual(projects.load()[folder].get("permission"), "full-access" if mode == "remote" else None)
                invite.assert_called_once_with(folder, pair_project.DEFAULT_API, mode, False,
                                               **({"encrypt": True} if secure else {}))
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.print"), \
                patch("builtins.input", return_value="3"), self.assertRaises(ValueError):
            pair_project.choose_binding(True)
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.print"), \
                patch("builtins.input", return_value="4"), self.assertRaises(ValueError):
            pair_project.choose_binding(False)
