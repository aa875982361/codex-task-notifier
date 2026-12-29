"""One persistent Codex conversation turn over a private app-server stdio connection."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import threading


class TurnError(Exception):
    def __init__(self, message, code="codex_failed"):
        super().__init__(message)
        self.code = code


def _answer_text(item):
    if item["type"] == "agentMessage" and item.get("phase") in (None, "final_answer"):
        return item["text"]
    return ""


def _run_turn(process, cwd, prompt, session, version):
    def send(message):
        process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        process.stdin.flush()

    def receive():
        line = process.stdout.readline()
        if not line:
            raise TurnError("Codex 连接中断，请检查本机 CLI 版本与登录状态")
        event = json.loads(line)
        if "id" in event and "method" in event:
            # No interactive client is present to grant permissions or answer questions.
            raise TurnError("Codex 需要交互确认，请在电脑上查看会话")
        return event

    def request(number, method, params):
        send({"id": number, "method": method, "params": params})
        while True:
            event = receive()
            if event.get("id") == number:
                if "error" in event:
                    raise TurnError(f"Codex {method} 失败，请检查本机会话、登录与 CLI 版本")
                return event["result"]

    request(1, "initialize", {
        "clientInfo": {"name": "codex-task-notifier", "version": version},
        "capabilities": {"experimentalApi": True},
    })
    send({"method": "initialized"})
    options = {"cwd": str(cwd), "sandbox": "workspace-write", "approvalPolicy": "never"}
    if session:
        result = request(2, "thread/resume", dict(options, threadId=session, excludeTurns=True))
    else:
        result = request(2, "thread/start", dict(options, threadSource="user", ephemeral=False))
    thread_id = result["thread"]["id"]
    if not thread_id or (session and thread_id != session) or Path(result["cwd"]).resolve() != cwd.resolve():
        raise TurnError("会话或项目目录不匹配", "wrong_session")

    turn_id = request(3, "turn/start", {
        "threadId": thread_id, "input": [{"type": "text", "text": prompt}],
    })["turn"]["id"]
    answer = ""
    while True:
        event = receive()
        params = event.get("params") or {}
        if params.get("threadId") != thread_id:
            continue
        if event.get("method") == "item/completed" and params.get("turnId") == turn_id:
            answer = _answer_text(params["item"]) or answer
        if event.get("method") == "turn/completed" and params["turn"]["id"] == turn_id:
            turn = params["turn"]
            if turn["status"] != "completed":
                raise TurnError("Codex 执行失败或已中断，请在电脑上查看会话")
            for item in turn.get("items", []):
                answer = _answer_text(item) or answer
            if not answer:
                raise TurnError("Codex 未返回最终答复", "missing_result")
            return thread_id, answer


def run_turn(command, cwd, prompt, session, version, timeout=3540):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_NOTIFY_", "CODEX_REMOTE_"))}
    for name in ("CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE"):
        env.pop(name, None)
    # Only this process has hooks disabled. The agent delivers the result once using the job ID.
    with subprocess.Popen(
        [*command, "app-server", "--disable", "hooks"], cwd=str(cwd), env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", start_new_session=os.name != "nt",
    ) as process:
        def terminate():
            # The npm CLI may have spawned a native app-server holding the pipes.
            if process.poll() is None:
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                       capture_output=True, timeout=5, check=True)
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                except (OSError, subprocess.SubprocessError):
                    process.kill()

        timed_out = threading.Event()

        def expire():
            timed_out.set()
            terminate()

        timer = threading.Timer(timeout, expire)
        timer.start()
        try:
            return _run_turn(process, cwd, prompt, session, version)
        except (TurnError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            if timed_out.is_set():
                raise TurnError("Codex 执行超时", "execution_timeout") from error
            if isinstance(error, TurnError):
                raise
            raise TurnError("Codex 通信异常，请检查本机 CLI 版本") from error
        finally:
            timer.cancel()
            try:
                process.communicate(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                terminate()
