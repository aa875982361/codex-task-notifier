"""Display a short-lived project invitation, keeping the Webhook on this computer."""
from __future__ import annotations

import base64
import json
import os
import platform
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import projects
import result_crypto

DEFAULT_API = "https://codex.nisonfuture.cn/api/notifications/v1"


def post(endpoint, data, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = Request(endpoint, data=json.dumps(data).encode(), headers=headers)
    with urlopen(req, timeout=10) as response:
        return None if response.status == 204 else json.load(response)


MODES = {
    "remote": "通知并允许远程任务（可读写文件和执行命令）",
    "notify": "仅接收通知和任务结果",
    "private": "隐私通知（不上传任务内容）",
}


def choose_machine():
    print("1. 单个项目（当前目录及其子目录）：", Path.cwd())
    print("2. 整个 Codex（本机未单独绑定的项目，已有项目连接优先）")
    print("从手机新建任务需要单个项目；整个 Codex 的远程任务只能继续已有会话。")
    choice = input("请选择绑定范围（1–2，回车取消）：").strip()
    if choice not in ("1", "2"):
        raise ValueError("已取消绑定")
    return choice == "2"


def choose_binding(encrypt=None):
    if not sys.stdin.isatty():
        raise ValueError("请先在 Codex 中选择绑定模式，再传入 --mode remote、notify 或 private，需要结果加密时加 --encrypt")
    # Keep 1–3 compatible with the original menu and respect explicit CLI flags.
    choices = [(mode, False) for mode in MODES] if encrypt is not True else []
    if encrypt is not False:
        choices.extend([("remote", True), ("notify", True)])
    for i, (mode, secure) in enumerate(choices, 1):
        suffix = "" if mode == "private" else " · 结果端到端加密" if secure else " · 结果未加密"
        print(f"{i}. {MODES[mode]}{suffix}")
    if encrypt is not False:
        print("结果加密会停用附件，远程指令仍由服务器明文处理。")
    choice = input(f"请选择绑定模式（1–{len(choices)}，回车取消）：").strip()
    if choice not in {str(i) for i in range(1, len(choices) + 1)}:
        raise ValueError("已取消绑定")
    return choices[int(choice) - 1]


def choose_mode():
    """Legacy callers accept only the original three mode names."""
    return choose_binding(False)[0]


def choose_permission():
    print("项目远程任务的会话权限（新建和续聊）")
    print("1. 自定义权限（默认）：保留工作区写入限制，不弹出审批。")
    print("2. 完全访问：不受 Codex 沙箱限制，可修改项目外文件、联网和执行命令，无需逐次审批。")
    choice = input("请选择权限（1–2，回车取消）：").strip()
    if choice not in ("1", "2"):
        raise ValueError("已取消权限设置")
    return "full-access" if choice == "2" else "custom"


def check_api(base):
    parsed = urlsplit(base)
    if not parsed.hostname or (parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1"))):
        raise ValueError("请使用 HTTPS 通知服务地址")


@contextmanager
def display(png, root, machine, mode, show):
    folder = projects.registry().parent
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".png", prefix="codex-pair-", dir=folder, delete=False) as qr:
        qr.write(png)
    try:
        print("绑定范围：", "整个 Codex（本机，单独绑定的项目优先）" if machine else f"单个项目（含子目录）：{root}")
        print("绑定模式：", MODES[mode])
        if machine and mode == "remote":
            print("只能继续已有会话，不能从手机新建任务。")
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
        yield
    finally:
        Path(qr.name).unlink(missing_ok=True)


def transfer(root, base, mode, show, machine, existing=None):
    """Transfer a key to a single scanner, preserving the active hook on recovery."""
    scope = "machine" if machine else "project"
    token = projects.token_of(existing) if existing else None
    binding = result_crypto.load_binding(token) if existing else result_crypto.new_binding()
    key_id = binding["keys"]["phone"]
    endpoint = base + "/result-transfers/"
    start = dict(restore=bool(existing), key_id=key_id)
    if existing:
        start["hook_id"] = binding["hook_id"]
    else:
        start.update(scope=scope, mode=mode, name=((platform.node() or "我的电脑") if machine else root.name)[:60])
    invite = post(endpoint + "start", start, token)
    if (invite.get("version") != 4 or invite.get("restore") is not bool(existing)
            or invite.get("key_id") != key_id or invite.get("scope") != scope
            or invite.get("mode") not in ("remote", "notify")
            or (existing and invite.get("hook_id") != binding["hook_id"])
            or (not existing and invite.get("mode") != mode)):
        raise ValueError("服务端未确认加密连接，未修改本地配置")
    if mode and existing and mode != invite["mode"]:
        raise ValueError("恢复不会更改权限，请去掉 --mode 后重试")
    token = token or invite["token"]
    if not result_crypto.KEY.fullmatch(token):
        raise ValueError("无效的配对响应")
    deadline = time.monotonic() + min(300, int(invite["expires_in"]))
    temp, png = result_crypto.transfer_qr(invite)
    print("恢复原连接的历史与新结果，不更改权限。" if existing else "结果端到端加密，附件已停用，远程指令仍为明文。")
    print("请勿分享二维码，请用原账号扫码恢复。" if existing else "请勿分享二维码，请用自己的账号扫码。")
    receipt = None
    delivery = None
    data = {"code": invite["code"]}
    with display(png, root, machine, invite["mode"], show):
        while time.monotonic() < deadline:
            time.sleep(2)
            try:
                state = post(endpoint + "status", data, token)
                if state.get("done"):
                    if (not receipt or state.get("receipt") != receipt or state.get("key_id") != key_id
                            or (existing and state["id"] != binding["hook_id"])):
                        raise ValueError("未确认手机安全保存密钥，已停止")
                    if existing:
                        print("已恢复解密密钥，原连接和权限保持不变。")
                        return
                    binding["hook_id"] = str(uuid.UUID(state["id"]))
                    try:
                        result_crypto.save(result_crypto.directory(token) / "binding.json", binding)
                    except OSError:
                        raise ValueError("电脑未能保存密钥，请检查本地磁盘和权限，未启用连接") from None
                    return result_crypto.PREFIX + base + "/hooks/codex/" + token, mode == "remote"
                if state.get("claim") and not state.get("delivered"):
                    if not delivery:
                        delivery, receipt = result_crypto.wrap(binding, invite, temp, state["claim"])
                    post(endpoint + "deliver", {**data, **delivery}, token)
            except HTTPError as error:
                if error.code < 500:
                    raise
            except (OSError, URLError):
                continue
    raise ValueError("二维码已过期，请重新生成")


def restore(url, root, machine, mode, show):
    if not result_crypto.encrypted(url):
        raise ValueError("未找到此目录或整机的原加密连接")
    base = result_crypto.transport(url).rsplit("/hooks/codex/", 1)[0]
    check_api(base)
    return transfer(root, base, mode, show, machine, existing=url)


def invite(root, api, mode, show, machine=False, encrypt=False):
    scope = "machine" if machine else "project"
    name = (platform.node() or "我的电脑") if machine else root.name
    base = api.rstrip("/")
    check_api(base)
    endpoint = base + "/project-pairings"
    if encrypt and mode == "private":
        raise ValueError("隐私通知不上传结果，无需加密，请用 notify 或 remote")
    if encrypt:
        return transfer(root, base, mode, show, machine)
    request = {"name": name[:60], "mode": mode, "scope": scope}
    invite = post(endpoint, request)
    if bool(invite.get("encrypted_results")) != encrypt:
        raise ValueError("服务端未确认加密模式，已停止绑定")
    if invite.get("mode") != mode or invite.get("scope") != scope:
        raise ValueError("服务端尚未支持电脑选择模式，请更新通知服务后重试")
    token = invite["token"]
    if not re.fullmatch("[A-Za-z0-9_-]{43}", token):
        raise ValueError("无效的配对响应")
    deadline = time.monotonic() + min(300, int(invite["expires_in"]))
    png = base64.b64decode(invite["qr"].split(",", 1)[1], validate=True)
    with display(png, root, machine, mode, show):
        while time.monotonic() < deadline:
            time.sleep(2)
            try:
                result = post(endpoint + "/status", {"scope": scope}, token)
            except HTTPError as error:
                if error.code < 500:
                    raise
                continue
            except (OSError, URLError):
                continue
            if result:
                if (result.get("encrypted_results") or result.get("phone")
                        or result.get("privacy_mode") != (mode == "private")
                        or result.get("remote_control_enabled") != (mode == "remote")):
                    raise ValueError("扫码结果和电脑选择的模式不一致，未写入绑定")
                url = base + "/hooks/codex/" + token
                if result["privacy_mode"]:
                    url += "/private"
                return url, mode == "remote"
        raise ValueError("二维码已过期，请重新生成")


def start_agent():
    folder = Path(__file__).resolve().parent
    command = (["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(folder / "ensure_agent.ps1")]
               if os.name == "nt" else ["sh", str(folder / "ensure_agent.sh")])
    try:
        subprocess.run(command, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        print("请在插件目录手动启动 Agent。", file=sys.stderr)
