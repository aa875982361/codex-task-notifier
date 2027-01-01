"""One persistent Codex conversation turn over a local app-server connection."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
import sys

import desktop_sync
import turn_media

WRITER_DELAYS = (1, 2, 4, 8, 15, 30)
FULL_ACCESS_PROFILE = ":danger-full-access"


class TurnError(Exception):
    def __init__(self, message, code="codex_failed"):
        super().__init__(message)
        self.code = code


def _answer_text(item):
    if item["type"] == "agentMessage" and item.get("phase") in (None, "final_answer"):
        return item["text"]
    return ""


class Stdio:
    def __init__(self, process):
        self.process = process

    def send(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def receive(self):
        return self.process.stdout.readline()


class Client:
    def __init__(self, transport, version):
        self.transport = transport
        self.info = self.request(1, "initialize", {
            "clientInfo": {"name": "codex-task-notifier", "version": version},
            "capabilities": {"experimentalApi": True},
        })
        self.send({"method": "initialized"})

    def send(self, message):
        self.transport.send(json.dumps(message, ensure_ascii=False))

    def receive(self):
        line = self.transport.receive()
        if not line:
            raise ConnectionError("Codex 连接中断")
        event = json.loads(line)
        if "id" in event and "method" in event:
            raise TurnError("Codex 需要交互确认，请在电脑上查看会话")
        return event

    def request(self, number, method, params, optional=False):
        self.send({"id": number, "method": method, "params": params})
        while True:
            event = self.receive()
            if event.get("id") != number:
                continue
            if "error" in event:
                if optional:
                    return None
                error = event["error"]
                if method == "thread/resume" and isinstance(error, dict):
                    conflict = f"thread {params['threadId']} already has an active writer"
                    if error.get("message") in (conflict, "thread-store conflict: " + conflict):
                        raise TurnError("原会话仍被其他 Codex 进程占用，本次未提交。请完全退出占用会话的桌面端后重试。",
                                        "thread_busy")
                raise TurnError(f"Codex {method} 失败，请检查本机会话、登录与 CLI 版本")
            return event["result"]


def _capture(source, item):
    if source is not None:
        value = turn_media.output(item)
        if value and item.get("type") not in ("commandExecution", "CommandExecution"):
            source.setdefault("outputs", []).append((value, None, None))


def _finished(thread_id, turn, answer="", source=None):
    if turn["status"] != "completed":
        raise TurnError("Codex 执行失败或已中断，请在电脑上查看会话")
    for item in turn.get("items", []):
        _capture(source, item)
        answer = _answer_text(item) or answer
    if not answer and source and source.get("outputs"):
        answer = "媒体已生成。"
    if not answer:
        raise TurnError("Codex 未返回最终答复", "missing_result")
    return thread_id, answer


def _wait(client, thread_id, turn_id, progress, source=None):
    if source is not None:
        source["turn_id"] = turn_id
    answer = ""
    while True:
        event = client.receive()
        params = event.get("params") or {}
        if params.get("threadId") != thread_id:
            continue
        method = event.get("method")
        if method in ("turn/started", "turn/completed") and params["turn"]["id"] == turn_id:
            if method == "turn/completed":
                return _finished(thread_id, params["turn"], answer, source)
            progress("thinking")
        if method in ("item/started", "item/completed") and params.get("turnId") == turn_id:
            item = params["item"]
            if method == "item/completed":
                _capture(source, item)
                answer = _answer_text(item) or answer
            if item["type"] in ("commandExecution", "fileChange", "mcpToolCall", "webSearch"):
                progress("working" if method == "item/started" else "thinking")
            elif item["type"] == "agentMessage" and item.get("phase") == "final_answer":
                progress("answering")


def _resume(client, cwd, session, options, shared, deadline, progress, check_binding):
    # Retry only an explicit refusal before turn/start. Never replay a prompt.
    delays = iter(WRITER_DELAYS)
    while True:
        if shared:
            current = client.request(6, "thread/read", {"threadId": session})["thread"]
            if current["id"] != session or desktop_sync.canonical(current["cwd"]) != cwd:
                raise TurnError("会话或项目目录不匹配", "wrong_session")
            if current.get("status", {}).get("type") == "active":
                raise TurnError("原会话正在执行，请完成后再继续")
        try:
            return client.request(2, "thread/resume", dict(options, threadId=session, excludeTurns=True))
        except TurnError as error:
            delay = next(delays, None)
            if error.code != "thread_busy" or delay is None or time.monotonic() + delay >= deadline:
                raise
            progress("reconnecting")
            time.sleep(delay)
            if time.monotonic() >= deadline:
                raise
            if check_binding:
                check_binding()


def _run_turn(client, cwd, prompt, session, progress, shared=False, images=(),
              deadline=float("inf"), check_binding=None, permission="custom"):
    options = {"cwd": str(cwd), "approvalPolicy": "never"}
    if permission == "full-access":
        # The named preset also identifies this permission choice to the desktop.
        options["permissions"] = FULL_ACCESS_PROFILE
        expected_sandbox = "dangerFullAccess"
    elif permission == "custom":
        options["sandbox"] = "workspace-write"
        expected_sandbox = "workspaceWrite"
    else:
        raise TurnError("未知的项目会话权限，未发送任务")
    if shared:
        options["config"] = {"features.hooks": False}
    if session:
        result = _resume(client, cwd, session, options, shared, deadline, progress, check_binding)
    else:
        project = desktop_sync.project_id(client.request, cwd)
        if project:
            options["projectId"] = project
        result = client.request(2, "thread/start", dict(options, threadSource="user", ephemeral=False))
    thread = result["thread"]
    thread_id = thread["id"]
    if (not thread_id or (session and thread_id != session)
            or desktop_sync.canonical(result["cwd"]) != cwd
            or (options.get("projectId") and thread.get("projectId") != options["projectId"])):
        raise TurnError("会话或项目目录不匹配", "wrong_session")
    if ((result.get("sandbox") or {}).get("type") != expected_sandbox
            or result.get("approvalPolicy") != "never"
            or (permission == "full-access"
                and (result.get("activePermissionProfile") or {}).get("id") != FULL_ACCESS_PROFILE)):
        raise TurnError("Codex 会话权限与项目配置不匹配，未发送任务，请检查 CLI 版本和权限限制")
    if session and thread.get("status", {}).get("type") == "active":
        raise TurnError("原会话正在执行，请完成后再继续")
    if check_binding:
        check_binding()
    if not session and not thread.get("name"):
        title = " ".join(prompt.strip().splitlines()[0].split())[:48]
        client.request(4, "thread/name/set", {"threadId": thread_id, "name": title}, optional=True)
    inputs = [{"type": "text", "text": prompt}]
    inputs.extend({"type": "localImage", "path": path} for path in images)
    turn_id = client.request(3, "turn/start", {
        "threadId": thread_id, "input": inputs,
    })["turn"]["id"]
    progress("thinking")
    return thread_id, turn_id


def _connect(path, version, deadline):
    transport = desktop_sync.SharedConnection(path, min(deadline, time.monotonic() + 3))
    try:
        client = Client(transport, version)
        if Path(client.info["codexHome"]).resolve() != path.parent.parent:
            raise ConnectionError("Codex 主目录不一致")
        transport.deadline = deadline
        return client
    except Exception:
        transport.close()
        raise


def _recover(path, version, deadline, thread_id, turn_id, source=None):
    # A lost connection is never a reason to resubmit a prompt.
    for delay in (1, 2, 4):
        if time.monotonic() + delay >= deadline:
            break
        time.sleep(delay)
        try:
            client = _connect(path, version, deadline)
            try:
                while time.monotonic() < deadline:
                    result = client.request(5, "thread/turns/list", {
                        "threadId": thread_id, "itemsView": "full", "limit": 5,
                    })
                    turn = next((item for item in result["data"] if item["id"] == turn_id), None)
                    if not turn:
                        break
                    if turn["status"] != "inProgress":
                        return _finished(thread_id, turn, source=source)
                    time.sleep(2)
            finally:
                client.transport.close()
        except OSError:
            continue
    raise TurnError("连接中断，请在电脑上核对原会话，未重复提交")


def run_turn(command, cwd, prompt, session, version, timeout=3540, progress=lambda phase: None, source=None,
             images=(), check_binding=None, permission="custom"):
    deadline = time.monotonic() + timeout
    cwd = desktop_sync.canonical(cwd)
    # Unsubscribing from a shared server can leave an idle thread locked.
    # For automatic handoff, own the process so we can wait for its exit.
    auto_open = not session and desktop_sync.auto_open_enabled()
    path = None if auto_open else desktop_sync.control_socket()
    if not path and not session and not auto_open and os.name != "nt":
        print("未找到共享服务，任务将独立执行，桌面侧栏可能需要手动刷新。", file=sys.stderr)
    if path:
        try:
            client = _connect(path, version, deadline)
        except Exception:
            # Only fall back before sending any mutating RPC.
            print("共享服务不可用，使用独立 Codex 连接。", file=sys.stderr)
        else:
            try:
                ids = _run_turn(client, cwd, prompt, session, progress, shared=True, images=images,
                                deadline=deadline, check_binding=check_binding, permission=permission)
                try:
                    return _wait(client, *ids, progress, source)
                except OSError:
                    progress("reconnecting")
                    return _recover(path, version, deadline, *ids, source)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                raise TurnError("共享服务连接异常，请核对本机会话，未重复提交") from error
            finally:
                client.transport.close()
    if time.monotonic() >= deadline:
        raise TurnError("任务准备超时，未执行任务", "execution_timeout")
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

        timer = threading.Timer(max(0, deadline - time.monotonic()), expire)
        timer.start()
        try:
            client = Client(Stdio(process), version)
            ids = _run_turn(client, cwd, prompt, session, progress, images=images,
                            deadline=deadline, check_binding=check_binding, permission=permission)
            result = _wait(client, *ids, progress, source)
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
                # A failed shim shutdown does not prove its child released the
                # lock. Keep the successful answer, but skip automatic navigation.
                released = False
            else:
                released = True
    # A private app-server owns the thread even after turn/completed. Only
    # hand it to the desktop once the process (including an npm shim) has exited.
    if auto_open and released and not timed_out.is_set():
        desktop_sync.open_thread(result[0])
    return result
