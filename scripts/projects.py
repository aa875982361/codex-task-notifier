"""Local folder bindings. No project file or secret needs to enter the repository."""
from __future__ import annotations

import argparse
import getpass
import desktop_sync
import json
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit


def registry():
    return Path.home() / ".codex" / "codex-task-projects.json"


def token_of(url):
    parsed = urlsplit(url)
    match = re.fullmatch(r".*/hooks/codex/([a-zA-Z0-9_-]+)(?:/private)?", parsed.path)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username
            or parsed.query or parsed.fragment or not match):
        raise ValueError("项目 Webhook 地址格式错误")
    return match.group(1)


def load():
    path = registry()
    if not path.exists():
        return {}
    records = json.loads(path.read_text(encoding="utf-8"))["projects"]
    routes = {}
    tokens = set()
    for item in records:
        root = Path(item["path"])
        if os.name == "nt" and root.is_absolute():
            root = Path(desktop_sync.windows_path(root))
        token = token_of(item["webhook"])
        if not isinstance(item.get("remote"), bool):
            raise ValueError("缺少项目权限配置")
        if not root.is_absolute() or root in routes or token in tokens or str(uuid.UUID(item["binding"])) != item["binding"]:
            raise ValueError("项目配置重复或格式不正确")
        routes[root] = item
        tokens.add(token)
    return routes


def match(routes, cwd):
    if not cwd or not Path(cwd).is_absolute():
        raise ValueError("无法确定任务目录，已跳过投递")
    folder = desktop_sync.canonical(cwd)
    for parent in (folder, *folder.parents):
        if parent in routes:
            return routes[parent]
    return None


def save(routes):
    path = registry()
    if not routes:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump({"projects": list(routes.values())}, stream, ensure_ascii=False, indent=2)
    os.replace(stream.name, path)


def pair_machine(args):
    import pair_project
    from webhook_notify import configured_url
    path = registry().parent / "codex-task-notifier.url"
    if os.environ.get("CODEX_NOTIFY_WEBHOOK_URL") or os.environ.get("CODEX_NOTIFY_URL_FILE"):
        raise ValueError("已有环境变量指定整机连接，请先检查原连接")
    previous = path.read_bytes() if path.exists() else None
    if configured_url() and not args.replace:
        raise ValueError("该电脑已有默认连接，如需替换请确认后使用 --replace")
    mode = args.mode or pair_project.choose_mode()
    url, remote = pair_project.invite(None, args.api or pair_project.DEFAULT_API, mode, not args.no_open, machine=True)
    if (path.read_bytes() if path.exists() else None) != previous:
        raise ValueError("等待扫码期间整机连接发生变化，已停止替换")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        stream.write(url + "\n")
    os.replace(stream.name, path)
    if remote:
        pair_project.start_agent()
    print("已绑定整机默认通知，单独绑定的项目仍使用原连接。")


def main():
    parser = argparse.ArgumentParser(description="绑定、列出或解除本机 Codex 项目")
    parser.add_argument("action", choices=["qr", "bind", "list", "unbind", "auto-open"])
    parser.add_argument("directory", nargs="?", default=".")
    parser.add_argument("--replace", action="store_true", help="确认替换原绑定")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--mode", choices=["remote", "notify", "private"], help="远程任务、仅通知或隐私通知")
    modes.add_argument("--notify-only", dest="mode", action="store_const", const="notify", help="仅通知")
    parser.add_argument("--machine", action="store_true", help="仅在明确需要整机默认连接时使用")
    parser.add_argument("--no-open", action="store_true", help="只输出二维码图片路径")
    parser.add_argument("--api", default=os.environ.get("CODEX_PROJECT_API"), help="通知服务地址，含 /notifications/v1")
    args = parser.parse_args()
    if (args.mode or args.machine) and args.action != "qr":
        parser.error("绑定模式只用于 qr")
    if args.action == "qr":
        import hook_health
        hook_health.check(notify=False)
    if args.machine:
        if args.directory != ".":
            parser.error("整机连接不能同时指定项目目录")
        return pair_machine(args)
    if args.action == "auto-open":
        if args.directory not in ("on", "off"):
            parser.error("使用 auto-open on 或 auto-open off")
        path = desktop_sync.setting()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(args.directory, encoding="utf-8")
        print("新会话自动打开已" + ("开启" if args.directory == "on" else "关闭"))
        return
    routes = load()
    root = desktop_sync.canonical(Path(args.directory).expanduser())
    if args.action == "list":
        for directory, item in routes.items():
            print(directory, token_of(item["webhook"])[:8] + "…", "允许远程" if item["remote"] else "仅通知")
        return
    if args.action == "unbind":
        if not routes.pop(root, None):
            raise ValueError("未找到该目录的绑定")
        save(routes)
        print("已解除绑定，后续通知使用上级目录或默认配置。")
        return
    if not root.is_dir() or root == root.parent:
        raise ValueError("请选择有效的项目目录")
    if args.action == "qr":
        import pair_project
        original = routes.get(root)
        if original and not args.replace:
            raise ValueError("该目录已绑定，请使用 --replace 确认替换")
        url, remote = pair_project.invite(root, args.api or pair_project.DEFAULT_API,
                                          args.mode or pair_project.choose_mode(), not args.no_open)
        routes = load()
        if routes.get(root) != original:
            raise ValueError("等待扫码期间绑定发生变化，请检查本地项目列表")
    else:
        line = getpass.getpass("请粘贴小程序的项目配置：") if sys.stdin.isatty() else sys.stdin.readline()
        prefix, _, value = line.strip().partition("=")
        if prefix not in ("CODEX_PROJECT_WEBHOOK_URL", "CODEX_PROJECT_NOTIFY_URL"):
            raise ValueError("请使用 qr 扫码绑定，bind 仅兼容旧版配置")
        url = json.loads(value).rstrip("/")
        remote = prefix == "CODEX_PROJECT_WEBHOOK_URL" and not url.endswith("/private")
    token = token_of(url)
    from webhook_notify import configured_url
    default = configured_url()
    if default and token in urlsplit(default).path.split("/"):
        raise ValueError("项目配置不能与默认配置共用")
    for folder, item in routes.items():
        if token_of(item["webhook"]) == token:
            if folder == root and item["webhook"] == url:
                print("该目录已绑定")
                return
            raise ValueError("此配置已使用，请为每个项目单独生成配置")
    if root in routes and not args.replace:
        raise ValueError("该目录已绑定，请使用 --replace 确认替换")
    routes[root] = {"path": str(root), "webhook": url, "binding": str(uuid.uuid4()), "remote": remote}
    save(routes)
    if args.action == "qr" and remote:
        pair_project.start_agent()
    print("已绑定", root, "及其子目录。", "允许远程操作，请保持新版 Agent 运行。" if remote else "仅接收通知。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        sys.exit(f"配置失败：{error}")
