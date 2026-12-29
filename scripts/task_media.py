"""Send only local media referenced by the final answer, outside the Stop timeout."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

import projects

MAX_BYTES = 100 * 1024 * 1024
# Inline Markdown links (including ordinary download links) and backtick paths.
LINK = re.compile(r'\]\(\s*(?:<([^>\r\n]+)>|((?:[^()\r\n]|\([^()\r\n]*\))+?))'
                  r'(?:\s+"[^"\r\n]*")?\s*\)|`([^`\r\n]+)`'
                  r'|^\s*((?:/|[A-Za-z]:[\\/]|file:/|sandbox:/)[^\r\n]+?)\s*$', re.MULTILINE)
FORMATS = {
    '.png': (0, (b'\x89PNG\r\n\x1a\n',)), '.gif': (0, (b'GIF87a', b'GIF89a')),
    '.jpg': (0, (b'\xff\xd8\xff',)), '.webp': (8, (b'WEBP',)),
    '.mp4': (4, (b'ftyp',)), '.webm': (0, (b'\x1a\x45\xdf\xa3',)),
}
FORMATS['.jpeg'] = FORMATS['.jpg']
FORMATS['.mov'] = FORMATS['.m4v'] = FORMATS['.mp4']


def is_image(item):
    return Path(item['name']).suffix.lower() in {'.png', '.jpg', '.jpeg', '.gif', '.webp'}


def local_path(raw, cwd):
    raw = raw.strip()
    if raw.startswith('sandbox:'):
        raw = raw[8:]
    if raw.startswith('file:'):
        parsed = urlsplit(raw)
        if parsed.netloc not in ('', 'localhost'):
            return None
        raw = parsed.path
    elif re.match(r'^[A-Za-z][a-zA-Z0-9+.-]*:', raw) and not re.match(r'^[A-Za-z]:[/\\]', raw):
        return None
    raw = unquote(re.split(r'[?#]', raw, 1)[0])
    if raw.startswith(('//', '\\\\')):
        return None
    if os.name == 'nt' and re.match(r'^/[a-zA-Z]:/', raw):
        raw = raw[1:]
    path = Path(raw).expanduser()
    if path.suffix.lower() not in FORMATS:
        return None
    return (cwd / path).resolve(strict=True)


def collect(url, payload):
    if payload.get('privacy_mode') or payload.get('event') == 'codex.session.active' or payload.get('hook_event_name') == 'UserPromptSubmit':
        return []
    if os.environ.get('CODEX_NOTIFY_MEDIA') == '0' or not re.fullmatch(r'.*/hooks/codex/[\w-]+', urlsplit(url).path):
        return []
    task = payload.get('task') or payload
    message = task.get('result') or task.get('last_assistant_message')
    if not isinstance(message, str) or not task.get('cwd'):
        return []
    cwd = Path(task['cwd'])
    if not cwd.is_absolute():
        return []
    cwd = cwd.resolve(strict=True)
    routes = projects.load()
    route = projects.match(routes, cwd)
    if route and route['webhook'] != url:
        return []
    root = Path(route['path']) if route else cwd
    roots = [root]
    session = task.get('session_id') or ''
    if re.fullmatch(r'[A-Za-z0-9_-]+', session):
        roots.append(Path.home() / '.codex' / 'generated_images' / session)
    roots.extend(Path(p).expanduser().resolve() for p in os.environ.get('CODEX_NOTIFY_MEDIA_DIRS', '').split(os.pathsep) if p)
    files = {}
    for match in LINK.finditer(message):
        try:
            path = local_path(next(v for v in match.groups() if v), cwd)
            if not path or path in files or not any(r.parent != r and r in path.parents for r in roots):
                continue
            owner = projects.match(routes, path.parent)
            if owner and owner != route:
                continue
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
                continue
            offset, markers = FORMATS[path.suffix.lower()]
            with path.open('rb') as stream:
                header = stream.read(16)
                if not header[offset:].startswith(markers) or (offset == 8 and not header.startswith(b'RIFF')):
                    continue
            files[path] = {'path': str(path), 'name': path.name, 'size': info.st_size,
                           'inode': info.st_ino, 'device': info.st_dev, 'modified': info.st_mtime_ns}
            if len(files) == 64:
                break
        except (ValueError, OSError, RuntimeError):
            continue
    return list(files.values())


def start(url, task_id, files):
    if not re.fullmatch(r'[a-fA-F0-9-]{36}', task_id):
        return
    options = {'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
    # Keep the webhook secret, paths and user data off the command line and disk.
    worker = subprocess.Popen([sys.executable, str(Path(__file__).resolve())],
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, **options)
    with worker.stdin:
        worker.stdin.write(json.dumps([url, task_id, files]).encode())


def api(endpoint, action, **fields):
    request = Request(endpoint, data=json.dumps({'action': action, **fields}).encode(),
                      headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=100) as response:
        return json.load(response)


def upload(endpoint, item):
    for attempt in range(3):
        try:
            with open(item['path'], 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns) != (
                        item['size'], item['device'], item['inode'], item['modified']):
                    break
                fields = {}
                if item.get('minimax'):
                    setting = 'CODEX_NOTIFY_PUBLIC_IMAGES' if is_image(item) else 'CODEX_NOTIFY_PUBLIC_VIDEOS'
                    if os.environ.get(setting) == '0':
                        break
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(chunk)
                    if stream.tell() != item['size']:
                        break
                    fields['sha256'] = digest.hexdigest()
                    stream.seek(0)
                target = api(endpoint, 'prepare', **fields)
                if target.get('ready'):
                    return
                dest = urlsplit(target['url'])
                if dest.scheme != 'https' or not (dest.hostname or '').endswith('.aliyuncs.com'):
                    raise ValueError('invalid OSS destination')
                headers = {**target['headers'], 'Content-Length': str(item['size'])}
                request = Request(target['url'], data=stream, method='PUT', headers=headers)
                try:
                    with urlopen(request, timeout=600) as response:
                        response.read(1024)
                except HTTPError as error:
                    if error.code != 409:  # PUT succeeded before a previous confirmation timed out.
                        raise
            if api(endpoint, 'complete').get('ready'):
                return
        except Exception:
            if attempt < 2:
                time.sleep(2 ** attempt)
    api(endpoint, 'failed')


def run(url, task_id, files):
    for index, item in enumerate(files):
        try:
            upload(f'{url}/media/{task_id}/{index}', item)
        except Exception:
            continue  # A single failed file must not block the rest of the answer.


if __name__ == '__main__':
    run(*json.load(sys.stdin))
