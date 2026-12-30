"""Structured local diagnostics. Never serialize requests, paths or raw exceptions."""
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError


def log(event, **fields):
    try:
        path = Path.home() / '.codex/logs/codex-task-media.jsonl'
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 5 * 1024 * 1024:
            path.replace(path.with_suffix('.jsonl.1'))
        record = dict(time=datetime.now().astimezone().isoformat(timespec='seconds'), event=event, **fields)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a', encoding='utf-8') as stream:
            stream.write(json.dumps(record) + '\n')
    except (OSError, ValueError, TypeError):
        pass


def reason(exc):
    if isinstance(exc, HTTPError):
        return 'HTTP_' + str(exc.code)
    if isinstance(exc, URLError):
        return 'network_' + type(exc.reason).__name__
    return type(exc).__name__
