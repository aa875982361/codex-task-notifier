"""Local folder bindings. No project file or secret needs to enter the repository."""
from __future__ import annotations

import argparse
import getpass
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
    folder = Path(cwd).resolve()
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


def main():
    parser = argparse.ArgumentParser(description="绑定、列出或解除本机 Codex 项目")
    parser.add_argument("action", choices=["bind", "list", "unbind"])
    parser.add_argument("directory", nargs="?", default=".")
    parser.add_argument("--replace", action="store_true", help="确认替换原绑定")
    args = parser.parse_args()
    routes = load()
    root = Path(args.directory).expanduser().resolve()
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
    line = getpass.getpass("请粘贴小程序的项目配置：") if sys.stdin.isatty() else sys.stdin.readline()
    prefix, _, value = line.strip().partition("=")
    if prefix not in ("CODEX_PROJECT_WEBHOOK_URL", "CODEX_PROJECT_NOTIFY_URL"):
        raise ValueError("请在小程序选择「项目文件夹」并复制专属配置")
    url = json.loads(value).rstrip("/")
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
    remote = prefix == "CODEX_PROJECT_WEBHOOK_URL" and not url.endswith("/private")
    routes[root] = {"path": str(root), "webhook": url, "binding": str(uuid.uuid4()), "remote": remote}
    save(routes)
    print("已绑定", root, "及其子目录。", "允许远程操作，请保持新版 Agent 运行。" if remote else "仅接收通知。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        sys.exit(f"配置失败：{error}")
