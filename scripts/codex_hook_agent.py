#!/usr/bin/env python3
"""Poll the default machine and authorized project queues on this computer."""

from __future__ import annotations

import json
import shutil
import threading
import codex_app_server
import desktop_sync
import media_log
import projects
import result_crypto
import task_inputs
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

AGENT_VERSION = "0.13.0"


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
    parsed = urlparse(result_crypto.transport(webhook_url))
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
        fail_job(base, token, job["id"], "codex_failed", "本地命令执行失败" if result_crypto.encrypted(configured_url()) else str(error))
    else:
        if result.returncode != 0:
            fail_job(base, token, job["id"], "codex_failed",
                     f"codex queue 入队失败（退出码 {result.returncode}），请检查 CLI 版本和原会话")


class ProjectWorker(threading.Thread):
    def __init__(self, root, route, job):
        super().__init__(target=execute_project, args=(root, route, job, self.set_phase))
        self.job_id = job["id"]
        self.binding = route["binding"]
        self.started_at = time.monotonic()
        self.phase = "starting"

    def set_phase(self, phase):
        self.phase = phase

    def progress(self):
        return {"job_id": self.job_id, "phase": self.phase,
                "elapsed_seconds": min(3600, int(time.monotonic() - self.started_at))}


def execute_project(root, route, job, progress=lambda phase: None):
    """Execute in the locally selected folder. Report only the final message."""
    # The server expires a running job 3600 s after claim. Reserve one minute
    # for claim/dispatch latency, process shutdown and the delivery retries.
    deadline = time.monotonic() + 3540
    base, token = agent_base_and_token(route["webhook"])
    binding = route["binding"]
    phase = "starting"

    def report(value):
        nonlocal phase
        if value != phase and (value == "reconnecting" or phase == "reconnecting"):
            media_log.log("job_phase", job=job["id"], phase=value)
        phase = value
        progress(value)

    def failed(code, message):
        media_log.log("job_failed", job=job["id"], phase=phase, code=code)
        if result_crypto.encrypted(route["webhook"]):
            message = "加密任务未完成，请检查电脑上的任务记录"
        request_json(f"{base}/jobs/{job['id']}/failed", token, {
            "project_binding": binding, "failure_code": code, "failure_message": message,
        })

    resume = job.get("kind") == "resume"
    session = job.get("session_id")
    prompt = job.get("prompt")
    cwd = Path(job["cwd"]) if resume and job.get("cwd") else root
    if (job.get("kind") not in ("resume", "new") or not isinstance(prompt, str) or not prompt.strip() or "\0" in prompt
            or (resume and not re.fullmatch(r"[A-Za-z0-9._:][A-Za-z0-9._:-]*", session or ""))):
        return failed("invalid_job", "远程任务格式错误")
    if not route["remote"] or not cwd.is_absolute() or not cwd.is_dir() or projects.match(projects.load(), cwd) != route:
        return failed("project_changed", "项目目录已变更或解除绑定")
    cwd = desktop_sync.canonical(cwd)
    try:
        permission = projects.permission_of(route)
    except ValueError as error:
        return failed("project_changed", str(error))

    def check_binding():
        try:
            if cwd.is_dir() and projects.match(projects.load(), cwd) == route:
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        raise codex_app_server.TurnError("项目绑定已变化，未执行任务", "project_changed")

    source = {}
    try:
        if "inputs" in job and result_crypto.encrypted(route["webhook"]):
            return failed("input_failed", "加密连接禁用附件")
        with task_inputs.prepare(base, token, binding, job) as (message, images):
            if "inputs" in job:
                check_binding()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return failed("execution_timeout", "任务准备超时，未执行任务")
            session, answer = codex_app_server.run_turn(
                codex_command(), cwd, message, session if resume else None, AGENT_VERSION,
                permission=permission,
                timeout=remaining, progress=report, source=source, images=images, check_binding=check_binding,
            )
    except task_inputs.InputError:
        return failed("input_failed", "附件下载或校验失败，未执行任务，请重新选择附件后提交")
    except codex_app_server.TurnError as error:
        return failed(error.code, str(error))
    except OSError:
        return failed("codex_not_found", "无法启动 Codex CLI")
    # A local permission change affects future submissions, not delivery of this result.
    current = projects.match(projects.load(), cwd)
    if not current or dict(current, permission=None) != dict(route, permission=None):
        return failed("project_changed", "项目绑定已变化，未发送结果")
    report("delivering")
    payload = webhook_notify.make_payload({"session_id": session, "turn_id": job["id"],
        "cwd": str(cwd), "last_assistant_message": answer})
    for attempt in range(3):
        try:
            webhook_notify.post_json(route["webhook"], payload, request_id=job["id"], source=source)
            return
        except (URLError, OSError, RuntimeError):
            time.sleep(attempt + 1)
    failed("delivery_failed", "Codex 已执行，但结果未能送达，请先检查本机记录")


def poll(base, token, metadata, root, route, running, *, draining=False):
    if route:
        metadata = dict(metadata, project_binding=route["binding"])
        worker = running.get(root)
        if isinstance(worker, ProjectWorker) and worker.is_alive() and worker.binding == route["binding"]:
            metadata["progress"] = worker.progress()
    secure = result_crypto.encrypted(route.get("webhook", "") if route else configured_url())
    if secure:
        metadata = dict(metadata, encrypted_results=True)
    status, detail = request_json(f"{base}/heartbeat", token, metadata, timeout=5)
    if status != 200:
        return status
    if not detail or bool(detail.get("project_mode")) != bool(route):
        return 409
    if draining or (running.get(root) and running[root].is_alive()):
        return status
    status, detail = request_json(f"{base}/jobs/claim", token, metadata, timeout=5)
    if status == 200 and detail and detail.get("job"):
        job = detail["job"]
        if secure and (not route or job.get("kind") == "resume"):
            try:
                job = result_crypto.resolve(token, job)
            except (OSError, ValueError, KeyError, TypeError):
                request_json(f"{base}/jobs/{job['id']}/failed", token, {
                    **({"project_binding": route["binding"]} if route else {}),
                    "failure_code": "cwd_not_found", "failure_message": "本地加密会话信息不可用",
                })
                return status
        if route:
            thread = ProjectWorker(root, route, job)
        else:
            thread = threading.Thread(target=execute_job, args=(base, token, job))
        running[root] = thread
        thread.start()
    return status


def version_number(value):
    return tuple(map(int, value.split(".")))


def acquire_or_upgrade():
    # Plugin caches can use different directories for successive versions.
    # Ask the old owner to drain. Each launcher only executes its own installed code.
    directory = Path.home() / ".codex"
    active = directory / "codex-task-notifier-agent.version"
    deadline = time.monotonic() + 3660
    while time.monotonic() < deadline:
        lock = acquire_single_instance_lock()
        if lock is not None:
            active.write_text(f"{os.getpid()} {AGENT_VERSION}", encoding="ascii")
            return lock
        try:
            pid, version = active.read_text(encoding="ascii").split()
            if not pid.isdecimal() or version_number(version) >= version_number(AGENT_VERSION):
                return None
            (directory / f"codex-task-upgrade-{pid}").touch()
        except (OSError, ValueError):
            return None
        time.sleep(2)
    return None


def waiting_for_handoff():
    request = Path.home() / ".codex" / f"codex-task-upgrade-{os.getpid()}"
    try:
        return 0 <= time.time() - request.stat().st_mtime < 10
    except OSError:
        return False


def newer_install():
    # Only restart the launcher at this path. Never execute a path provided by a job.
    try:
        manifest = Path(__file__).resolve().parents[1] / ".codex-plugin" / "plugin.json"
        version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
        return version_number(version) > version_number(AGENT_VERSION)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def main() -> int:
    instance_lock = acquire_or_upgrade()
    if instance_lock is None:
        return 0
    metadata = {"platform": "windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else platform.system().lower(),
                "agent_version": AGENT_VERSION, "codex_version": codex_version()}
    print("Codex Hook Agent 已启动。关闭后将停止领取任务。")
    running = {}
    while True:
        try:
            handoff = waiting_for_handoff()
            updating = handoff or newer_install()
            if updating and not any(worker.is_alive() for worker in running.values()):
                if handoff:
                    (Path.home() / ".codex" / f"codex-task-upgrade-{os.getpid()}").unlink(missing_ok=True)
                    return 0
                return 75
            routes = projects.load()
            targets = [(root, route, route["webhook"]) for root, route in routes.items()
                       if route["remote"] and root.is_dir() and not webhook_notify.is_privacy_url(route["webhook"])]
            default = configured_url()
            if default and not webhook_notify.is_privacy_url(default):
                targets.append((None, None, default))
            if not targets:
                return 0
            for root, route, url in targets:
                if updating and not (running.get(root) and running[root].is_alive()):
                    continue
                try:
                    base, token = agent_base_and_token(url)
                    status = poll(base, token, metadata, root, route, running, draining=updating)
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
