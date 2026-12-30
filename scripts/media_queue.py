"""Local restart journal. The server may request indices, never local paths."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError

import projects
import task_media
import webhook_notify
from media_log import log, reason

TTL = 7 * 86400


def directory():
    return Path.home() / '.codex' / 'task-media'


def fingerprint(url):
    return hashlib.sha256(url.encode()).hexdigest()


def authorize(item, destination, check_file=True):
    if os.environ.get('CODEX_NOTIFY_MEDIA') == '0':
        raise PermissionError()
    cwd = Path(item['cwd']).resolve(strict=True)
    routes = projects.load()
    route = projects.match(routes, cwd)
    url = route['webhook'] if route else webhook_notify.configured_url()
    if (not url or webhook_notify.is_privacy_url(url) or fingerprint(url) != destination
            or (route and route['binding']) != item['binding']):
        raise PermissionError()
    if not check_file:
        return url
    if item.get('minimax'):
        setting = 'CODEX_NOTIFY_PUBLIC_IMAGES' if task_media.is_image(item) else 'CODEX_NOTIFY_PUBLIC_VIDEOS'
        if os.environ.get(setting) == '0':
            raise PermissionError()
    switch = 'CODEX_NOTIFY_AUTO_MEDIA' if item.get('source') == 'generated' else 'CODEX_NOTIFY_LINKED_MEDIA'
    if os.environ.get(switch) == '0':
        raise PermissionError()
    path = Path(item['path'])
    if path.resolve() != path or not task_media.permitted(path, cwd, item['session'], routes, route):
        raise PermissionError()
    return url


def save(path, record):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf8', dir=path.parent, delete=False) as stream:
        json.dump(record, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


def spawn(*args):
    options = {'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
    subprocess.Popen([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), *args],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)


def enqueue(url, task_id, files):
    if str(uuid.UUID(task_id)) != task_id:
        raise ValueError('invalid task ID')
    directory().mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory() / (task_id + '.json')
    # A replay must not replace the original file identities or slot ordering.
    guard = lock(task_id)
    if not guard:
        return
    with guard:
        if not path.exists():
            save(path, dict(created=time.time(), destination=fingerprint(url), files=files))
    log('queued', task=task_id, count=len(files))
    spawn('--work', task_id)


def lock(name):
    stream = (directory() / (name + '.lock')).open('a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return stream
    except OSError:
        stream.close()


def process(path, manual=False):
    task_id = path.stem
    if str(uuid.UUID(task_id)) != task_id:
        raise ValueError('invalid task ID')
    guard = lock(task_id)
    if not guard:
        return True
    with guard:
        if not path.exists():
            return False
        record = json.loads(path.read_text(encoding='utf8'))
        files = record['files']
        if time.time() - record['created'] > TTL:
            path.unlink()
            log('expired', task=task_id)
            return False

        def validate(item):
            return authorize(item, record['destination'])

        url = authorize(files[0], record['destination'], check_file=False)
        indices = {i for i, item in enumerate(files) if not item.get('done') and (manual or not item.get('failed'))}
        if not indices and any(item.get('failed') and item.get('resumable') and not item.get('done') for item in files):
            response = task_media.api(f'{url}/media/{task_id}/status', 'status')
            indices = set(response.get('retry', []))
            indices.update(i for i, item in enumerate(files) if item.pop('offline', False))
        if indices:
            task_media.run(url, task_id, files, lambda: save(path, record), indices, validate)
        if all(item.get('done') for item in files):
            path.unlink()
            return False
        return any(not item.get('done') and item.get('resumable') for item in files)


def recover():
    if os.environ.get('CODEX_NOTIFY_MEDIA') != '0' and next(directory().glob('*.json'), None):
        spawn('--monitor')


def monitor():
    guard = lock('monitor')
    if not guard:
        return
    with guard:
        while True:
            waiting = False
            for path in directory().glob('*.json'):
                try:
                    waiting = process(path) or waiting
                except Exception as exc:
                    log('recovery_error', task=path.stem, reason=reason(exc))
                    permanent = isinstance(exc, HTTPError) and exc.code in (401, 403, 404, 410)
                    waiting |= isinstance(exc, OSError) and not permanent and not isinstance(exc, (PermissionError, FileNotFoundError))
            if not waiting:
                return
            time.sleep(30)


def backfill(task_id, session, turn, cwd):
    route = projects.match(projects.load(), cwd)
    url = route['webhook'] if route else webhook_notify.configured_url()
    event = dict(session_id=session, turn_id=turn, cwd=str(cwd))
    files = task_media.collect(url, event)
    if not files:
        sys.exit('未找到本轮可补传的生成记录。')
    payload = webhook_notify.media_manifest(event, files)
    ack = task_media.api(f'{url}/media/{task_id}/backfill', 'backfill', **payload)
    if ack.get('task_id') != task_id or not webhook_notify.start_media(url, payload, files, ack):
        sys.exit('服务未接受补传。')
    print('已加入补传队列', task_id)


def main():
    import argparse
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--backfill', nargs=3, metavar=('TASK', 'SESSION', 'TURN'), help='为当前目录的历史纯文字任务补传')
    group.add_argument('--retry', type=uuid.UUID, help='补传本机队列中的历史任务')
    group.add_argument('--work', type=uuid.UUID, help=argparse.SUPPRESS)
    group.add_argument('--monitor', action='store_true', help=argparse.SUPPRESS)
    group.add_argument('--list', action='store_true', help='列出未完成的任务 ID')
    args = parser.parse_args()
    if args.list:
        for path in directory().glob('*.json'):
            print(path.stem)
    elif args.backfill:
        task, session, turn = args.backfill
        backfill(str(uuid.UUID(task)), session, turn, Path.cwd())
    elif args.monitor:
        monitor()
    else:
        path = directory() / (str(args.work or args.retry) + '.json')
        if args.retry and not path.is_file():
            sys.exit('未找到待补传记录。')
        if process(path, manual=bool(args.retry)):
            recover()
        if args.retry and path.exists():
            sys.exit('附件尚未完成，请查看本机附件日志。')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        log('queue_error', reason=reason(exc))
        sys.exit('附件队列处理失败：' + reason(exc))
