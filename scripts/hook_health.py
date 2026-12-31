"""Read the host's effective hook state without changing its trust settings."""
import os
import subprocess
import sys
import threading

from codex_app_server import Client, Stdio
from media_log import log, reason

REQUIRED = {'sessionStart', 'userPromptSubmit', 'stop'}


def problems(data):
    missing = set(REQUIRED)
    issues = set()
    for hook in data['data'][0]['hooks']:
        if hook.get('source') != 'plugin' or (hook.get('pluginId') or '').split('@')[0] != 'codex-task-notifier':
            continue
        event = hook['eventName']
        if event not in REQUIRED:
            continue
        missing.discard(event)
        if not hook.get('enabled') or hook.get('trustStatus') not in ('trusted', 'managed'):
            issues.add(event)
    return sorted(missing | issues)


def inspect(command):
    with subprocess.Popen([*command, 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, encoding='utf8') as process:
        timer = threading.Timer(6, process.kill)
        timer.start()
        try:
            client = Client(Stdio(process), '0.11.3')
            return client.request(2, 'hooks/list', {'cwds': [os.getcwd()]})
        finally:
            try:
                process.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
            timer.cancel()


def check(command=None, notify=True):
    try:
        if not command:
            from codex_hook_agent import codex_command
            command = codex_command()
        issues = problems(inspect(command))
    except Exception as exc:
        log('hook_check_unavailable', reason=reason(exc))
        print('无法检查 Hook 信任状态，请在 Codex /hooks 中核对。', file=sys.stderr)
        return False
    if not issues:
        return True
    log('hook_warning', events=issues)
    message = '请打开 Codex /hooks，检查并重新授权 codex-task-notifier。'
    print(message, ', '.join(issues), file=sys.stderr, flush=True)
    if notify:
        try:
            if sys.platform == 'darwin':
                subprocess.run(['osascript', '-e', f'display notification "{message}" with title "Codex Hook"'], timeout=3)
            elif os.name == 'nt':
                subprocess.Popen(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                                  f"(New-Object -ComObject WScript.Shell).Popup('{message}', 20, 'Codex Hook', 48)"])
            else:
                subprocess.run(['notify-send', 'Codex Hook', message], timeout=3)
        except (OSError, subprocess.SubprocessError):
            pass
    return False


if __name__ == '__main__':
    if check(notify=False):
        print('Codex Task Notifier Hook 已启用且受信任。')
    else:
        sys.exit(1)
