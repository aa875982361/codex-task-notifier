"""Local folder bindings. No project file or secret needs to enter the repository."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import getpass
import desktop_sync
import result_crypto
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


@contextmanager
def binding_lock():
    # Never hold this lock while waiting for input, a phone, or the network.
    directory = registry().parent
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "codex-task-bindings.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def token_of(url):
    parsed = urlsplit(result_crypto.transport(url))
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


def restore_existing(args, url, root):
    import pair_project
    encrypted = bool(url and result_crypto.encrypted(url))
    if args.reset_key:
        if not encrypted:
            raise ValueError("未找到可重置的加密连接")
        return False
    if encrypted and args.encrypt is False:
        if not args.replace:
            raise ValueError("关闭已有连接的结果加密需明确使用 --replace --no-encrypt")
        return False
    if encrypted and args.replace and args.encrypt is None:
        raise ValueError("已有加密连接。恢复请用 restore，改为普通连接请明确使用 --replace --no-encrypt")
    if args.action == "restore" or encrypted:
        pair_project.restore(url or "", root, args.machine, args.mode, not args.no_open)
        return True
    return False


def new_pairing(args, root):
    import pair_project
    mode, encrypt = (args.mode, args.encrypt) if args.mode else pair_project.choose_binding(args.encrypt)
    options = {"machine": True} if args.machine else {}
    if encrypt:
        options["encrypt"] = True
    return pair_project.invite(root, args.api or pair_project.DEFAULT_API, mode, not args.no_open, **options)


def pair_machine(args):
    import pair_project
    from webhook_notify import configured_url
    path = registry().parent / "codex-task-notifier.url"
    if os.environ.get("CODEX_NOTIFY_WEBHOOK_URL") or os.environ.get("CODEX_NOTIFY_URL_FILE"):
        raise ValueError("已有环境变量指定整机连接，请先检查原连接")
    previous = path.read_bytes() if path.exists() else None
    current = configured_url()
    if restore_existing(args, current, None):
        return
    if current and current != (previous or b"").decode("utf-8").strip():
        raise ValueError("整机连接由插件数据目录指定，请先检查原连接")
    if current and not args.replace:
        raise ValueError("该电脑已有默认连接，如需替换请确认后使用 --replace")
    url, remote = new_pairing(args, None)
    with binding_lock():
        if (path.read_bytes() if path.exists() else None) != previous or configured_url() != current:
            raise ValueError("等待扫码期间整机连接发生变化，已停止替换")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            stream.write(url + "\n")
        os.replace(stream.name, path)
    if remote:
        pair_project.start_agent()
    print("已绑定本机的整个 Codex，单独绑定的项目仍使用原连接。")


def main():
    parser = argparse.ArgumentParser(description="绑定整个 Codex 或单个项目，管理本机项目连接")
    parser.add_argument("action", choices=["qr", "restore", "bind", "list", "unbind", "auto-open"])
    parser.add_argument("directory", nargs="?", help="单个项目目录。交互式 qr 省略目录时先选择绑定范围")
    parser.add_argument("--replace", action="store_true", help="确认替换原绑定")
    parser.add_argument("--reset-key", action="store_true", help="明确创建新密钥和新连接，旧结果不迁移")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--mode", choices=["remote", "notify", "private"], help="远程任务、仅通知或隐私通知")
    modes.add_argument("--notify-only", dest="mode", action="store_const", const="notify", help="仅通知")
    parser.add_argument("--machine", action="store_true", help="整个 Codex（仅限本机，单独绑定的项目优先）")
    encryption = parser.add_mutually_exclusive_group()
    encryption.add_argument("--encrypt", action="store_true", default=None, help="开启结果端到端加密，关闭附件上传")
    encryption.add_argument("--no-encrypt", dest="encrypt", action="store_false", help="使用普通连接（新绑定默认），保留附件功能")
    parser.add_argument("--no-open", action="store_true", help="只输出二维码图片路径")
    parser.add_argument("--api", default=os.environ.get("CODEX_PROJECT_API"), help="通知服务地址，含 /notifications/v1")
    args = parser.parse_args()
    if args.encrypt is False and args.action != "qr":
        parser.error("--no-encrypt 只用于 qr")
    if args.reset_key and not (args.action == "qr" and args.encrypt and args.replace):
        parser.error("重置请明确使用 qr --encrypt --replace --reset-key")
    if args.action == "restore" and (args.replace or args.mode):
        parser.error("恢复不允许更改权限或替换连接")
    if (args.mode or args.machine or args.encrypt) and args.action not in ("qr", "restore"):
        parser.error("绑定模式只用于 qr")
    if args.machine and args.directory is not None:
        parser.error("整机连接不能同时指定项目目录")
    if args.action == "qr":
        if args.directory is None and not args.machine and sys.stdin.isatty():
            import pair_project
            args.machine = pair_project.choose_machine()
        import hook_health
        hook_health.check(notify=False)
    if args.machine:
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
    root = desktop_sync.canonical(Path(args.directory or ".").expanduser())
    if args.action == "list":
        for directory, item in routes.items():
            permission = "远程任务" if item["remote"] else "仅通知"
            protection = "结果加密" if result_crypto.encrypted(item["webhook"]) else "结果未加密"
            label = "隐私通知" if item["webhook"].endswith("/private") else f"{permission} · {protection}"
            print(directory, token_of(item["webhook"])[:8] + "…", label)
        return
    if args.action == "unbind":
        with binding_lock():
            routes = load()
            if not routes.pop(root, None):
                raise ValueError("未找到该目录的绑定")
            save(routes)
        print("已解除绑定，后续通知使用上级目录或默认配置。")
        return
    if not root.is_dir() or root == root.parent:
        raise ValueError("请选择有效的项目目录")
    original = routes.get(root)
    if args.action in ("qr", "restore"):
        import pair_project
        if restore_existing(args, original and original["webhook"], root):
            return
        if original and not args.replace:
            raise ValueError("该目录已绑定，请使用 --replace 确认替换")
        url, remote = new_pairing(args, root)
    else:
        if original and result_crypto.encrypted(original["webhook"]):
            raise ValueError("已有加密连接，改为普通连接请使用 qr --replace --no-encrypt")
        line = getpass.getpass("请粘贴小程序的项目配置：") if sys.stdin.isatty() else sys.stdin.readline()
        prefix, _, value = line.strip().partition("=")
        if prefix not in ("CODEX_PROJECT_WEBHOOK_URL", "CODEX_PROJECT_NOTIFY_URL"):
            raise ValueError("请使用 qr 扫码绑定，bind 仅兼容旧版配置")
        url = json.loads(value).rstrip("/")
        if result_crypto.encrypted(url):
            raise ValueError("加密连接仅支持扫码绑定")
        remote = prefix == "CODEX_PROJECT_WEBHOOK_URL" and not url.endswith("/private")
    with binding_lock():
        routes = load()
        if routes.get(root) != original:
            raise ValueError("等待期间绑定发生变化，请检查本地项目列表")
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
