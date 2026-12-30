"""Recognize only successful output records for a specific local Codex turn."""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path


def home():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser().resolve()


def generated(session):
    if isinstance(session, str) and re.fullmatch(r'[A-Za-z0-9_-]+', session):
        return home() / 'generated_images' / session


def output(item):
    """Do not scrape prompts, shell output, MCP text, input images or preview paths."""
    if not isinstance(item, dict) or item.get('status') != 'completed' or item.get('failure'):
        return
    kind = item.get('type')
    if kind in ('Extension', 'extension'):
        kind = item.get('kind')
    if kind in ('image_gen.generation', 'video_gen.generation', 'imageGeneration', 'videoGeneration',
                'ImageGeneration', 'VideoGeneration', 'image_generation_end', 'video_generation_end'):
        path = item.get('savedPath') or item.get('saved_path')
        if isinstance(path, str) and Path(path).is_absolute():
            return path
    if kind not in ('CommandExecution', 'commandExecution') or item.get('exit_code', item.get('exitCode')) != 0:
        return
    # Only simple, successful render commands with an unambiguous last output.
    command = item.get('command')
    if isinstance(command, list) and len(command) == 3 and command[1] in ('-lc', '-c'):
        command = command[2]
    if isinstance(command, str):
        if re.search(r'[;&|<>$\x60\n*?]', command) or os.name == 'nt':
            return
        try:
            command = shlex.split(command)
        except ValueError:
            return
    if not isinstance(command, list) or len(command) < 3 or not all(isinstance(v, str) for v in command):
        return
    program = Path(command[0]).name.lower()
    if program not in ('ffmpeg', 'ffmpeg.exe', 'magick', 'magick.exe') or command[-2] == '-i':
        return
    if program.startswith('magick') and command[1] in ('identify', 'display', 'mogrify', 'animate', 'compare'):
        return
    if program.startswith('ffmpeg') and '-i' not in command:
        return
    if command[-1] in command[1:-1] or command[-1].startswith('-'):
        return
    dest = Path(command[-1])
    if dest.is_absolute():
        return str(dest)
    if item.get('cwd') and Path(item['cwd']).is_absolute():
        return str(Path(item['cwd']) / dest)


def transcript(session, hint):
    sessions = home() / 'sessions'
    if hint and Path(hint).is_file():
        path = Path(hint).resolve(strict=True)
    else:
        matches = list(sessions.glob(f'*/*/*/rollout-*-{session}.jsonl'))
        if len(matches) != 1:
            return
        path = matches[0].resolve(strict=True)
    if sessions in path.parents and path.name.endswith(f'-{session}.jsonl') and path.is_file():
        return path


def records(session, turn, hint, log):
    if not generated(session) or not turn:
        return
    try:
        path = transcript(session, hint)
        if not path:
            log('no_turn_record')
            return
        # Bound Stop latency even for very long sessions with embedded media.
        deadline = time.monotonic() + 1.5
        with path.open('rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            if size > 96 * 1024 * 1024:
                stream.seek(size - 96 * 1024 * 1024)
                stream.readline()
                log('turn_tail_only')
            for line in stream:
                if time.monotonic() > deadline:
                    log('turn_read_timeout')
                    break
                if str(turn).encode() not in line[:1024] or b'event_msg' not in line[:128] or not any(key in line[:512] for key in
                        (b'item_completed', b'image_generation_end', b'video_generation_end')):
                    continue
                try:
                    row = json.loads(line)
                    event = row['payload']
                    if (row['type'] != 'event_msg' or event.get('turn_id') != turn
                            or event.get('thread_id', session) != session):
                        continue
                    kind = event.get('type')
                    if kind not in ('item_completed', 'image_generation_end', 'video_generation_end'):
                        continue
                    item = event['item'] if kind == 'item_completed' else event
                    value = output(item)
                    if value:
                        start = event.get('started_at_ms')
                        end = event.get('completed_at_ms')
                        if item.get('type') in ('CommandExecution', 'commandExecution') and not (start and end):
                            continue
                        yield value, start, end
                except (ValueError, KeyError, AttributeError, TypeError):
                    log('invalid_turn_record')
    except (ValueError, OSError, RuntimeError, TypeError) as exc:
        log('turn_unavailable', reason=type(exc).__name__)
