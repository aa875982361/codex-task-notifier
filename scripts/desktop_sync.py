"""Local Codex desktop integration. No remote inputs choose the transport or URL."""
from __future__ import annotations

import ntpath
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid


def setting():
    return Path.home() / ".codex" / "codex-task-auto-open"


def auto_open_enabled():
    try:
        return setting().read_text(encoding="utf-8").strip() == "on"
    except FileNotFoundError:
        # Prefer sidebar notifications without navigation on Unix desktops.
        return os.name == "nt" or sys.platform not in ("darwin", "linux")
    except (OSError, UnicodeError):
        print("无法读取自动打开设置，本次不跳转。", file=sys.stderr)
        return False


def open_thread(thread_id):
    try:
        if not auto_open_enabled():
            return
        if not isinstance(thread_id, str) or not re.fullmatch(r"[0-9a-f-]{36}", thread_id):
            return
        if str(uuid.UUID(thread_id)) != thread_id:
            return
        url = "codex://threads/" + thread_id
        if os.name == "nt":
            os.startfile(url)
        else:
            command = ["open", "-g"] if sys.platform == "darwin" else ["xdg-open"]
            subprocess.Popen([*command, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    except (ValueError, TypeError, AttributeError, OSError):
        print("无法打开 Codex 会话，请检查本机 codex:// 链接关联。", file=sys.stderr)


def windows_path(path):
    value = str(path).replace("/", "\\")
    if value.lower().startswith("\\\\?\\unc\\"):
        value = "\\\\" + value[8:]
    elif re.match(r"^\\\\\?\\[a-zA-Z]:\\", value):
        value = value[4:]
    value = ntpath.normpath(value)
    return value[0].upper() + value[1:] if value[1:2] == ":" else value


def canonical(path):
    path = Path(windows_path(path) if os.name == "nt" else path).resolve()
    return Path(windows_path(path)) if os.name == "nt" else path


def project_id(request, cwd):
    """Only use an unambiguous registered root. Never create or move a project."""
    cursor = None
    matches = set()
    for page in range(10):
        result = request(10 + page, "project/list", {"limit": 100, "cursor": cursor}, optional=True)
        if not result:
            return None
        for project in result.get("data", []):
            for root in project.get("roots", []):
                path = root.get("path")
                if not isinstance(path, str) or not Path(path).is_absolute():
                    continue
                try:
                    if canonical(path) == cwd:
                        matches.add(project["id"])
                except (OSError, ValueError, RuntimeError):
                    continue
        cursor = result.get("nextCursor")
        if not cursor:
            return next(iter(matches)) if len(matches) == 1 else None
    return None


def socket_path():
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    return home / "app-server-control" / "app-server-control.sock"


def control_socket():
    if not hasattr(socket, "AF_UNIX") or not hasattr(os, "getuid"):
        return None
    path = socket_path()
    home = path.parent.parent
    try:
        # Newer macOS builds use a shorter socket path in a private directory.
        target = path.resolve()
        if path.is_socket() and target.stat().st_uid == os.getuid() and all(
            not p.is_symlink() and p.stat().st_uid == os.getuid() and not p.stat().st_mode & 0o022
            for p in (home, path.parent, target.parent)
        ):
            return path
    except (OSError, RuntimeError):
        pass
    return None


class SharedConnection:
    """Use an existing local WebSocket only. Never start a daemon or dial TCP."""
    def __init__(self, path, deadline):
        import websocket  # optional websocket-client
        self.deadline = deadline
        conn = socket.socket(socket.AF_UNIX)
        try:
            conn.settimeout(2)
            conn.connect(str(path))
            self.ws = websocket.create_connection("ws://localhost/", socket=conn,
                                                  suppress_origin=True, redirect_limit=0, timeout=2)
        except Exception:
            conn.close()
            raise
        self.errors = (websocket.WebSocketException, OSError)

    def send(self, line):
        try:
            self.ws.send(line)
        except self.errors as error:
            raise ConnectionError from error

    def receive(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        try:
            self.ws.settimeout(remaining)
            return self.ws.recv()
        except self.errors as error:
            raise ConnectionError from error

    def close(self):
        try:
            self.ws.close(timeout=0.5)
        except self.errors:
            self.ws.shutdown()
