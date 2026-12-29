import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import codex_hook_agent as agent


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = {
            "id": "request-1", "session_id": "session-1", "source_task_id": "task-1",
            "cwd": tmp.name, "prompt": '--继续 "测试" & %PATH% $(echo hi)\n第二行 \\"末尾\\',
        }
        self.queue = ["queue", "--thread", "session-1", "--message=" + self.job["prompt"], "--resume"]

    @patch.object(agent, "fail_job")
    @patch("subprocess.run")
    def test_queue_original_thread_once(self, run, fail):
        run.return_value.returncode = 0
        with patch.dict(os.environ, CODEX_REMOTE_RESUME_REQUEST_ID="stale", CODEX_REMOTE_SOURCE_TASK_ID="stale"):
            agent.execute_job("base", "token", self.job)
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["codex", "app-server", "daemon", "start"], ["codex", *self.queue],
        ])
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["cwd"], self.job["cwd"])
            self.assertFalse(call.kwargs.get("shell"))
            self.assertNotIn("CODEX_REMOTE_RESUME_REQUEST_ID", call.kwargs["env"])
            self.assertNotIn("CODEX_REMOTE_SOURCE_TASK_ID", call.kwargs["env"])
        fail.assert_not_called()

    @patch.object(agent, "fail_job")
    @patch("subprocess.run")
    def test_queue_success_with_resume_warning_is_not_retried(self, run, fail):
        run.side_effect = [
            subprocess.TimeoutExpired("daemon", 30),
            subprocess.CompletedProcess("queue", 0, stderr="Warning: message was queued, but could not resume thread"),
        ]
        agent.execute_job("base", "token", self.job)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0], ["codex", *self.queue])
        fail.assert_not_called()

    @patch.object(agent, "fail_job")
    @patch("subprocess.run")
    def test_failed_queue_reports_failure_without_fallback_or_prompt(self, run, fail):
        run.side_effect = [subprocess.CompletedProcess("daemon", 0), subprocess.CompletedProcess("queue", 2)]
        agent.execute_job("base", "token", self.job)
        self.assertEqual(run.call_count, 2)
        fail.assert_called_once()
        self.assertEqual(fail.call_args.args[:4], ("base", "token", "request-1", "codex_failed"))
        self.assertNotIn(self.job["prompt"], fail.call_args.args[4])

    @patch.object(agent, "fail_job")
    @patch("subprocess.run")
    def test_invalid_jobs_do_not_launch_codex(self, run, fail):
        for fields in ({"cwd": ""}, {"session_id": ""}, {"prompt": "ab\0cd"}):
            agent.execute_job("base", "token", {**self.job, **fields})
        run.assert_not_called()
        self.assertEqual(fail.call_count, 3)

    @unittest.skipUnless(os.name == "posix" and shutil.which("pwsh"), "requires pwsh and POSIX test shim")
    def test_powershell_passes_literal_reply_as_one_native_argument(self):
        work = Path(self.job["cwd"])
        shim = work / "codex"
        shim.write_text(
            '#!/usr/bin/env python3\nimport json, sys\n'
            'with open("commands", "a") as out: print(json.dumps(sys.argv[1:]), file=out)\n'
        )
        shim.chmod(0o700)
        script = (SCRIPTS / "start_agent.ps1").read_text(encoding="ascii")
        functions = script[script.index("function ConvertTo-NativeArgument"):script.index("$config = Get-AgentConfig")]
        subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference = 'Stop'\n" + functions + "Invoke-CodexJob ($env:TEST_JOB | ConvertFrom-Json)"],
            env={**os.environ, "TEST_JOB": json.dumps(self.job), "PATH": str(work) + os.pathsep + os.environ["PATH"]},
            cwd=work, check=True, timeout=15,
        )
        commands = [json.loads(line) for line in (work / "commands").read_text().splitlines()]
        self.assertEqual(commands, [["app-server", "daemon", "start"], self.queue])
