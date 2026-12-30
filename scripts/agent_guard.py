"""Restart a failed polling process, but respect normal exits and an existing owner."""
import subprocess
import sys
import time
from pathlib import Path


def supervise():
    command = [sys.executable, "-X", "utf8", str(Path(__file__).with_name("codex_hook_agent.py"))]
    failures = 0
    while True:
        start = time.monotonic()
        code = subprocess.call(command)
        if code in (0, 2, 130, -2, -15):
            return code
        if time.monotonic() - start >= 60:
            failures = 0
        if failures >= 5:
            return code
        time.sleep(2 ** failures)
        failures += 1


if __name__ == "__main__":
    try:
        import hook_health
        import media_queue
        hook_health.check()
        try:
            media_queue.recover()
        except OSError as error:
            print('附件队列未启动', type(error).__name__, file=sys.stderr)
        sys.exit(supervise())
    except KeyboardInterrupt:
        sys.exit(130)
