"""User-invoked launcher for desktops supporting the shared local daemon."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import codex_app_server
import desktop_sync


def desktop_command(target=None):
    if sys.platform == "darwin":
        apps = [Path(target)] if target else [Path("/Applications/Codex.app"), Path("/Applications/ChatGPT.app")]
        app = next((p for p in apps if p.is_dir() and p.suffix == ".app"), None)
        if app is None:
            raise RuntimeError("请指定已安装的 Codex 桌面应用路径。")
        app = app.resolve()
        resources = app / "Contents/Resources"
        bundled = [resources / "codex-cli/CodexCLI.app/Contents/MacOS/codex", resources / "codex"]
        cli = next((str(p) for p in bundled if p.is_file() and os.access(p, os.X_OK)), "codex")
        return cli, ["/usr/bin/open", "--env", "CODEX_APP_SERVER_USE_LOCAL_DAEMON=1", "-a", str(app)]
    if sys.platform == "linux":
        app = shutil.which(target or "codex-desktop")
        if not app:
            raise RuntimeError("请指定已安装的 Codex 桌面程序路径。")
        return "codex", [app]
    raise RuntimeError("侧栏启动器只用于 macOS 和 Linux。")


def ensure_service(cli):
    # Never start a second server over an existing socket, or stop other clients.
    path = desktop_sync.control_socket()
    if not path:
        if os.path.lexists(desktop_sync.socket_path()):
            raise RuntimeError("本机控制套接字未通过检查，请核对目录权限。")
        subprocess.run([cli, "app-server", "daemon", "start"], cwd=Path.home(),
                       stdin=subprocess.DEVNULL, check=True, timeout=60)
        path = desktop_sync.control_socket()
    if not path:
        raise RuntimeError("未找到可信的本机控制套接字，请检查 Codex 服务和目录权限。")
    try:
        client = codex_app_server._connect(path, "sidebar", time.monotonic() + 3)
        client.transport.close()
    except Exception as error:
        raise RuntimeError("无法连接当前 Codex 主目录的共享服务。") from error


def main(target=None):
    cli, command = desktop_command(target)
    if sys.platform == "darwin":
        processes = subprocess.check_output(["/bin/ps", "-axww", "-o", "comm="], text=True, errors="replace")
        if any(p.startswith(command[-1] + "/Contents/MacOS/") for p in processes.splitlines()):
            raise RuntimeError("桌面端正在运行，请完全退出后再启动。不会关闭当前窗口。")
    if desktop_sync.auto_open_enabled():
        raise RuntimeError("本机已明确开启自动打开。请先运行 python3 scripts/projects.py auto-open off。")
    if os.environ.get("CODEX_APP_SERVER_FORCE_CLI") == "1" or os.environ.get("CODEX_CLI_PATH"):
        raise RuntimeError("当前桌面端指定了独立 CLI，无法切换到共享服务。")
    try:
        from websocket import create_connection  # noqa: F401
    except ImportError:
        raise RuntimeError("请先在 Agent 的 Python 环境安装 websocket-client。") from None
    ensure_service(cli)
    import hook_health
    hook_health.check([cli])
    env = dict(os.environ, CODEX_APP_SERVER_USE_LOCAL_DAEMON="1")
    os.execvpe(command[0], command, env)


if __name__ == "__main__":
    if len(sys.argv) > 2:
        sys.exit("用法：start_sidebar.command [桌面应用路径]")
    try:
        main(*sys.argv[1:])
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, codex_app_server.TurnError) as error:
        sys.exit(f"未能启动侧栏同步。{error}")
