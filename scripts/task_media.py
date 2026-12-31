"""Collect validated turn outputs and explicit links, then upload in the background."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

import projects
import result_crypto
import turn_media
from media_log import log, reason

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


def permitted(path, cwd, session, routes, route):
    roots = [Path(route['path']) if route else cwd]
    generated = turn_media.generated(session)
    if generated:
        roots.append(generated)
    for entry in os.environ.get('CODEX_NOTIFY_MEDIA_DIRS', '').split(os.pathsep):
        if entry and Path(entry).expanduser().is_absolute():
            roots.append(Path(entry).expanduser().resolve())
    if not any(r.parent != r and r in path.parents for r in roots):
        return False
    owner = projects.match(routes, path.parent)
    return not owner or owner == route


def collect(url, payload, source=None):
    if result_crypto.encrypted(url):
        return []
    if payload.get('privacy_mode') or payload.get('event') == 'codex.session.active' or payload.get('hook_event_name') == 'UserPromptSubmit':
        return []
    if os.environ.get('CODEX_NOTIFY_MEDIA') == '0' or not re.fullmatch(r'.*/hooks/codex/[\w-]+', urlsplit(url).path):
        return []
    task = payload.get('task') or payload
    message = task.get('result') or task.get('last_assistant_message') or ''
    if not task.get('cwd') or not Path(task['cwd']).is_absolute():
        return []
    cwd = Path(task['cwd']).resolve(strict=True)
    routes = projects.load()
    route = projects.match(routes, cwd)
    if route and route['webhook'] != url:
        log('route_mismatch')
        return []
    session = task.get('session_id') or ''
    source = source or {}
    turn = source.get('turn_id') or task.get('turn_id')
    trace = hashlib.sha256(f'{session}/{turn}'.encode()).hexdigest()[:12]
    files = {}

    def candidates():
        if session and turn and os.environ.get('CODEX_NOTIFY_AUTO_MEDIA') != '0':
            for raw, start_ms, end_ms in source.get('outputs', []):
                yield 'generated', raw, start_ms, end_ms
            hint = source.get('transcript_path') or task.get('transcript_path')
            for raw, start_ms, end_ms in turn_media.records(session, turn, hint, log):
                yield 'generated', raw, start_ms, end_ms
        if isinstance(message, str) and os.environ.get('CODEX_NOTIFY_LINKED_MEDIA') != '0':
            for match in LINK.finditer(message):
                yield 'linked', next(v for v in match.groups() if v), None, None

    for origin, raw, start_ms, end_ms in candidates():
        def skip(code):
            log('skip', trace=trace, source=origin, reason=code)
        try:
            if origin == 'generated':
                candidate = Path(raw)
                if candidate.suffix.lower() not in FORMATS or not candidate.is_absolute():
                    continue
                path = candidate.resolve(strict=True)
                if candidate.is_symlink() or path.parent != candidate.parent.resolve():
                    skip('symlink')
                    continue
            else:
                path = local_path(raw, cwd)
            if not path:
                continue
            if not permitted(path, cwd, session, routes, route):
                skip('outside_scope')
                continue
            info = path.stat()
            key = (info.st_dev, info.st_ino) if info.st_ino else path
            if key in files:
                skip('duplicate')
                continue
            if origin == 'generated' and (info.st_nlink != 1
                    or (start_ms and info.st_mtime_ns // 1000000 < start_ms - 1000)
                    or (end_ms and info.st_mtime_ns // 1000000 > end_ms + 1000)):
                skip('not_turn_output')
                continue
            if (not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES
                    or len(path.name) > 255 or re.search(r'[\\\x00-\x1f]', path.name)):
                skip('invalid_size_or_name')
                continue
            offset, markers = FORMATS[path.suffix.lower()]
            with path.open('rb') as stream:
                header = stream.read(16)
                if not header[offset:].startswith(markers) or (offset == 8 and not header.startswith(b'RIFF')):
                    skip('invalid_header')
                    continue
            log('identified', source=origin, trace=trace, index=len(files), size=info.st_size, format=path.suffix.lower())
            files[key] = {'path': str(path), 'name': path.name, 'size': info.st_size,
                          'inode': info.st_ino, 'device': info.st_dev, 'modified': info.st_mtime_ns,
                          'cwd': str(cwd), 'binding': route and route['binding'], 'session': session,
                          'trace': trace, 'source': origin}
            if len(files) == 64:
                log('limit_reached', trace=trace)
                break
        except (ValueError, OSError, TypeError, RuntimeError) as exc:
            skip(reason(exc))
    log('collected', trace=trace, count=len(files))
    return list(files.values())


def start(url, task_id, files):
    import media_queue
    media_queue.enqueue(url, task_id, files)


def api(endpoint, action, **fields):
    request = Request(endpoint, data=json.dumps({'action': action, **fields}).encode(),
                      headers={'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=100) as response:
            data = json.load(response)
            log('response', action=action, status=getattr(response, 'status', 200), ready=data.get('ready') is True)
            return data
    except HTTPError as exc:
        code = ''
        try:
            value = json.loads(exc.read(1024)).get('error')
            if value in ('media_unavailable', 'storage_error', 'invalid_media', 'media_not_found',
                         'invalid_hook_token', 'invalid_media_hash', 'media_not_prepared'):
                code = value
        except (OSError, ValueError, AttributeError):
            pass
        log('response', action=action, status=exc.code, code=code)
        raise


class Progress:
    def __init__(self, stream, length, offset, total, context):
        self.stream, self.left = stream, length
        self.total, self.sent, self.context = total, offset, context
        self.last = offset

    def read(self, n=-1):
        data = self.stream.read(min(n, self.left) if n >= 0 else self.left)
        if self.left and not data:
            raise EOFError()
        self.left -= len(data)
        self.sent += len(data)
        if data and (not self.left or self.sent - self.last >= 4 * 1024 * 1024):
            log('progress', **self.context, sent=self.sent, total=self.total)
            self.last = self.sent
        return data


class FileChanged(Exception):
    pass


def check(stream, item):
    info = os.fstat(stream.fileno())
    if (info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns) != (
            item['size'], item['device'], item['inode'], item['modified']):
        raise FileChanged()


def put(target, stream, item, context):
    check(stream, item)
    dest = urlsplit(target['url'])
    if dest.scheme != 'https' or not (dest.hostname or '').endswith('.aliyuncs.com'):
        raise ValueError('invalid OSS destination')
    length = target.get('length', item['size'])
    offset = target.get('offset', 0)
    if not (0 <= offset < item['size'] and 0 < length <= item['size'] - offset):
        raise ValueError('invalid range')
    stream.seek(offset)
    headers = {**target['headers'], 'Content-Length': str(length)}
    body = Progress(stream, length, offset, item['size'], context)
    request = Request(target['url'], data=body, method='PUT', headers=headers)
    with urlopen(request, timeout=600) as response:
        response.read(1024)
        log('put', **context, status=getattr(response, 'status', 200))
    check(stream, item)


def upload(endpoint, item, context=None, checkpoint=lambda: None):
    context = context or {}
    failure = 'unconfirmed'
    for attempt in range(3):
        stage = 'open'
        try:
            if item.get('uploaded'):
                stage = 'complete'
                try:
                    if api(endpoint, 'complete').get('ready'):
                        return True
                except HTTPError as error:
                    if error.code not in (409, 422):
                        raise
                item.pop('uploaded', None)
                checkpoint()
            with open(item['path'], 'rb') as stream:
                check(stream, item)
                fields = {}
                if item.get('minimax'):
                    setting = 'CODEX_NOTIFY_PUBLIC_IMAGES' if is_image(item) else 'CODEX_NOTIFY_PUBLIC_VIDEOS'
                    if os.environ.get(setting) == '0':
                        failure = 'public_disabled'
                        break
                    stage = 'digest'
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(chunk)
                    check(stream, item)
                    fields['sha256'] = digest.hexdigest()
                elif item.get('resumable'):
                    fields['multipart'] = True
                stage = 'prepare'
                target = api(endpoint, 'prepare', **fields)
                if target.get('ready'):
                    return True
                stage = 'put'
                if 'parts' in target:
                    for part in target['parts']:
                        put(part, stream, item, context)
                else:
                    try:
                        put(target, stream, item, context)
                    except HTTPError as error:
                        if error.code != 409:
                            raise
                item['uploaded'] = True
                checkpoint()
            stage = 'complete'
            if api(endpoint, 'complete').get('ready'):
                return True
        except Exception as exc:
            failure = reason(exc)
            log('attempt_failed', **context, stage=stage, attempt=attempt + 1, reason=failure)
            if isinstance(exc, (FileChanged, FileNotFoundError, PermissionError)) or (
                    isinstance(exc, HTTPError) and stage != 'put' and exc.code in (400, 401, 403, 404, 410)):
                break
        if attempt < 2:
            time.sleep(2 ** attempt)
    log('failed', **context, reason=failure)
    return api(endpoint, 'failed').get('ready') is True


def run(url, task_id, files, checkpoint=lambda: None, indices=None, validate=None):
    for index, item in enumerate(files):
        if item.get('done') or (indices is not None and index not in indices):
            continue
        context = dict(task=task_id, index=index, trace=item.get('trace'))
        try:
            if validate:
                validate(item)
            log('upload', **context)
            if upload(f'{url}/media/{task_id}/{index}', item, context, checkpoint):
                item['done'] = True
                log('ready', **context)
            else:
                item['failed'] = True
        except Exception as exc:
            log('worker_error', **context, reason=reason(exc))
            item['failed'] = True
            # If the failure report itself could not reach the service, resume
            # after a network outage rather than leaving a phantom pending slot.
            if isinstance(exc, (OSError, TimeoutError)) and not isinstance(exc, (PermissionError, HTTPError)):
                item['offline'] = True
        checkpoint()
