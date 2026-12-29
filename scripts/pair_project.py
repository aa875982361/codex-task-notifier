"""Display a short-lived project invitation, keeping the Webhook on this computer."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import projects

DEFAULT_API = "https://codex.nisonfuture.cn/api/notifications/v1"


def post(endpoint, data, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = Request(endpoint, data=json.dumps(data).encode(), headers=headers)
    with urlopen(req, timeout=10) as response:
        return None if response.status == 204 else json.load(response)


def invite(root, api, allow_remote, show):
    base = api.rstrip("/")
    parsed = urlsplit(base)
    if not parsed.hostname or (parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1"))):
        raise ValueError("请使用 HTTPS 通知服务地址")
    endpoint = base + "/project-pairings"
    invite = post(endpoint, {"name": root.name[:60], "allow_remote": allow_remote})
    token = invite["token"]
    if not re.fullmatch("[A-Za-z0-9_-]{43}", token):
        raise ValueError("无效的配对响应")
    deadline = time.monotonic() + min(300, int(invite["expires_in"]))
    folder = projects.registry().parent
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".png", prefix="codex-pair-", dir=folder, delete=False) as qr:
        qr.write(base64.b64decode(invite["qr"].split(",", 1)[1], validate=True))
    try:
        print("绑定目录：", root)
        print("请用小程序首页「扫码绑定」，5 分钟内有效。确认前请保持本窗口打开。")
        print("二维码：", qr.name, flush=True)
        if show:
            try:
                if os.name == "nt":
                    os.startfile(qr.name)
                else:
                    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", qr.name],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                print("请手动打开上面的 PNG 图片。")
        while time.monotonic() < deadline:
            time.sleep(2)
            try:
                result = post(endpoint + "/status", {}, token)
            except HTTPError as error:
                if error.code < 500:
                    raise
                continue
            except (OSError, URLError):
                continue
            if result:
                url = base + "/hooks/codex/" + token
                if result["privacy_mode"]:
                    url += "/private"
                return url, allow_remote and result["remote_control_enabled"] and not result["privacy_mode"]
        raise ValueError("二维码已过期，请重新生成")
    finally:
        Path(qr.name).unlink(missing_ok=True)


def start_agent():
    folder = Path(__file__).resolve().parent
    command = (["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(folder / "ensure_agent.ps1")]
               if os.name == "nt" else ["sh", str(folder / "ensure_agent.sh")])
    try:
        subprocess.run(command, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        print("请在插件目录手动启动 Agent。", file=sys.stderr)
