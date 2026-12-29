#!/usr/bin/env python3
"""Poll the default machine and authorized project queues on this computer."""

from __future__ import annotations

import json
import shutil
import threading
import projects
import webhook_notify
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

AGENT_VERSION = "0.6.0"


def acquire_single_instance_lock():
    """Hold a per-user process lock for the lifetime of this agent."""

    lock_path = Path.home() / ".codex" / "codex-task-notifier-agent.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = lock_path.open("a+", encoding="ascii")
    try:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_file.close()
        return None
    lock_file.seek(0)
    lock_file.truncate()
    lock_file.write(str(os.getpid()))
    lock_file.flush()
    return lock_file


def configured_url() -> str:
    value = os.environ.get("CODEX_NOTIFY_WEBHOOK_URL", "").strip()
    if value:
        return value
    path = Path.home() / ".codex" / "codex-task-notifier.url"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def agent_base_and_token(webhook_url: str) -> tuple[str, str]:
    parsed = urlparse(webhook_url)
    parts = [part for part in parsed.path.split("/") if part]
    try:
        hook_index = parts.index("hooks")
        if parts[hook_index + 1] != "codex":
            raise ValueError
        token = parts[hook_index + 2]
    except (ValueError, IndexError):
        raise ValueError("Webhook URL does not contain /hooks/codex/<token>") from None
    prefix = "/".join(parts[:hook_index])
    base_path = f"/{prefix}/agent" if prefix else "/agent"
    return f"{parsed.scheme}://{parsed.netloc}{base_path}", token


def request_json(url: str, token: str, payload: dict, timeout: float = 15):
    request = Request(url, data=json.dumps(payload, ensure_ascii=False).encode(), method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8",
        "User-Agent": f"codex-hook-agent/{AGENT_VERSION}",
    })
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except HTTPError as error:
        body = error.read()
        detail = json.loads(body) if body else {"error": f"HTTP {error.code}"}
        return error.code, detail


def codex_version() -> str:
    try:
        result = subprocess.run(["codex", "--version"], capture_output=True, text=True, timeout=10, check=False)
        return (result.stdout or result.stderr).strip()[:80]
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def fail_job(base: str, token: str, job_id: str, code: str, message: str) -> None:
    request_json(f"{base}/jobs/{job_id}/failed", token, {"failure_code": code, "failure_message": message[:500]})


def ensure_local_daemon(cwd: Path, env: dict) -> None:
    # A startup failure must not prevent saving the reply in the local queue.
    try:
        daemon = subprocess.run(
            ["codex", "app-server", "daemon", "start"], cwd=str(cwd), env=env,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
        )
        if daemon.returncode:
            print("Codex 本地服务启动失败，仍将尝试入队。", file=sys.stderr)
    except subprocess.TimeoutExpired:
        print("Codex 本地服务启动超时，仍将尝试入队。", file=sys.stderr)


def codex_command():
    if os.name != "nt":
        return ["codex"]
    exe = shutil.which("codex.exe")
    if exe:
        return [exe]
    shim = Path(shutil.which("codex.cmd") or "codex.cmd").parent
    for folder in [shim / "node_modules", shim.parent]:
        entry = folder / "@openai/codex/bin/codex.js"
        if entry.is_file():
            return ["node.exe", str(entry)]
    raise FileNotFoundError("Codex CLI")


def execute_job(base: str, token: str, job: dict) -> None:
    cwd = Path(str(job.get("cwd") or ""))
    if not job.get("cwd") or not cwd.is_dir():
        fail_job(base, token, job["id"], "cwd_not_found", "原任务工作目录不存在")
        return
    if projects.match(projects.load(), cwd.resolve()):
        fail_job(base, token, job["id"], "project_changed", "该目录已单独绑定，请从项目配置提交")
        return
    session = job.get("session_id") or ""
    prompt = job.get("prompt") or ""
    if not re.fullmatch(r"[A-Za-z0-9._:][A-Za-z0-9._:-]*", session) or not prompt.strip() or "\0" in prompt:
        fail_job(base, token, job["id"], "invalid_job", "会话 ID 或回复内容无效")
        return
    # A shared daemon must never inherit the linkage of a single request.
    env = os.environ.copy()
    env.pop("CODEX_REMOTE_RESUME_REQUEST_ID", None)
    env.pop("CODEX_REMOTE_SOURCE_TASK_ID", None)
    try:
        ensure_local_daemon(cwd, env)
        result = subprocess.run(
            [*codex_command(), "queue", "--thread", session, "--message=" + prompt, "--resume"],
            stdin=subprocess.DEVNULL, cwd=str(cwd), env=env, check=False,
        )
    except FileNotFoundError:
        fail_job(base, token, job["id"], "codex_not_found", "未找到 Codex CLI")
    except OSError as error:
        fail_job(base, token, job["id"], "codex_failed", str(error))
    else:
        if result.returncode != 0:
            fail_job(base, token, job["id"], "codex_failed",
                     f"codex queue 入队失败（退出码 {result.returncode}），请检查 CLI 版本和原会话")


def execute_project(root, route, job):
    """Execute in the locally selected folder. Report only the final message."""
    base, token = agent_base_and_token(route["webhook"])
    binding = route["binding"]

    def failed(code, message):
        request_json(f"{base}/jobs/{job['id']}/failed", token, {
            "project_binding": binding, "failure_code": code, "failure_message": message,
        })

    resume = job.get("kind") == "resume"
    session = job.get("session_id")
    prompt = job.get("prompt")
    cwd = Path(job["cwd"]) if resume and job.get("cwd") else root
    if (job.get("kind") not in ("resume", "new") or not prompt or "\0" in prompt
            or (resume and not re.fullmatch(r"[A-Za-z0-9._:][A-Za-z0-9._:-]*", session or ""))):
        return failed("invalid_job", "远程任务格式错误")
    if not route["remote"] or not cwd.is_absolute() or not cwd.is_dir() or projects.match(projects.load(), cwd) != route:
        return failed("project_changed", "项目目录已变更或解除绑定")
    try:
        # Stop is disabled for this invocation. The explicit callback below supplies a
        # stable turn key even when the Codex CLI has no plugin installed.
        cmd = [*codex_command(), "exec", "--disable", "hooks", "--sandbox", "workspace-write",
               "--skip-git-repo-check", "--json"]
        if resume:
            cmd.extend(["resume", session])
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_NOTIFY_", "CODEX_REMOTE_"))}
        result = subprocess.run([*cmd, "-"], cwd=str(cwd), env=env, input=prompt,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=3540)
    except subprocess.TimeoutExpired:
        return failed("execution_timeout", "Codex 执行超时")
    except OSError:
        return failed("codex_not_found", "无法启动 Codex CLI")
    if result.returncode:
        return failed("codex_failed", f"Codex 执行失败（退出码 {result.returncode}），请检查本机登录与 CLI 版本")
    answer = ""
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "thread.started":
            if resume and session != event.get("thread_id"):
                return failed("wrong_session", "会话不匹配")
            session = event.get("thread_id")
        if event.get("type") == "item.completed" and event["item"].get("type") == "agent_message":
            answer = event["item"].get("text", "")
    if not session or not answer:
        return failed("missing_result", "Codex 未返回会话或最终答复")
    if projects.match(projects.load(), cwd) != route:
        return failed("project_changed", "项目绑定已变化，未发送结果")
    payload = webhook_notify.make_payload({"session_id": session, "turn_id": job["id"],
        "cwd": str(cwd), "last_assistant_message": answer})
    for attempt in range(3):
        try:
            webhook_notify.post_json(route["webhook"], payload, request_id=job["id"])
            return
        except (URLError, OSError, RuntimeError):
            time.sleep(attempt + 1)
    failed("delivery_failed", "Codex 已执行，但结果未能送达，请先检查本机记录")


def poll(base, token, metadata, root, route, running):
    if route:
        metadata = dict(metadata, project_binding=route["binding"])
    status, detail = request_json(f"{base}/heartbeat", token, metadata, timeout=5)
    if status != 200:
        return status
    if not detail or bool(detail.get("project_mode")) != bool(route):
        return 409
    if running.get(root) and running[root].is_alive():
        return status
    status, detail = request_json(f"{base}/jobs/claim", token, metadata, timeout=5)
    if status == 200 and detail and detail.get("job"):
        job = detail["job"]
        if route:
            thread = threading.Thread(target=execute_project, args=(root, route, job))
        else:
            thread = threading.Thread(target=execute_job, args=(base, token, job))
        running[root] = thread
        thread.start()
    return status


def main() -> int:
    instance_lock = acquire_single_instance_lock()
    if instance_lock is None:
        return 0
    metadata = {"platform": "windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else platform.system().lower(),
                "agent_version": AGENT_VERSION, "codex_version": codex_version()}
    print("Codex Hook Agent 已启动。关闭后将停止领取任务。")
    running = {}
    while True:
        try:
            routes = projects.load()
            targets = [(root, route, route["webhook"]) for root, route in routes.items()
                       if route["remote"] and root.is_dir() and not webhook_notify.is_privacy_url(route["webhook"])]
            default = configured_url()
            if default and not webhook_notify.is_privacy_url(default):
                targets.append((None, None, default))
            if not targets:
                return 0
            for root, route, url in targets:
                try:
                    base, token = agent_base_and_token(url)
                    status = poll(base, token, metadata, root, route, running)
                    if status == 403 and not route and len(targets) == 1:
                        return 2
                    if status >= 400 and status != 403:
                        print(f"{root or '默认配置'} 连接失败 HTTP {status}", file=sys.stderr)
                except (OSError, RuntimeError, ValueError):
                    print(f"{root or '默认配置'} 连接失败，稍后重试", file=sys.stderr)
            time.sleep(5)
        except KeyboardInterrupt:
            return 0
        except (ValueError, OSError, KeyError, TypeError) as error:
            print(f"项目配置读取失败：{error}", file=sys.stderr)
            time.sleep(10)


if __name__ == "__main__":
    raise SystemExit(main())
