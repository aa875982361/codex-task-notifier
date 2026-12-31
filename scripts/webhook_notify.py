#!/usr/bin/env python3
"""Forward Codex completion and session-activity hooks to one webhook URL."""

from __future__ import annotations

import projects
import result_crypto
import task_media
from media_log import log, reason
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


PLUGIN_NAME = "codex-task-notifier"
SCHEMA_VERSION = "1"
DEFAULT_URL_FILE = Path.home() / ".codex" / f"{PLUGIN_NAME}.url"


def hook_result() -> None:
    json.dump({"continue": True}, sys.stdout)
    sys.stdout.write("\n")


def configured_url() -> str:
    """Resolve the URL from one environment value or one single-line file."""
    environment_url = os.environ.get("CODEX_NOTIFY_WEBHOOK_URL", "").strip()
    if environment_url:
        return validate_url(environment_url)

    candidates = []
    explicit_path = os.environ.get("CODEX_NOTIFY_URL_FILE", "").strip()
    if explicit_path:
        candidates.append(Path(explicit_path).expanduser())

    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if plugin_data:
        candidates.append(Path(plugin_data) / "webhook.url")

    candidates.append(DEFAULT_URL_FILE)
    for path in candidates:
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return validate_url(value)
    return ""


def validate_url(value: str) -> str:
    parsed = urlparse(result_crypto.transport(value))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("webhook URL must be an absolute http:// or https:// URL")
    return value


def is_privacy_url(value: str) -> bool:
    return urlparse(value).path.rstrip("/").endswith("/private")


def stable_delivery_id(event: Mapping[str, Any]) -> str:
    session_id = str(event.get("session_id") or "")
    turn_id = str(event.get("turn_id") or "")
    if session_id and turn_id:
        identity = f"turn|{session_id}|{turn_id}".encode("utf-8")
    else:
        identity = json.dumps(
            event, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    return hashlib.sha256(identity).hexdigest()


def make_privacy_payload(event: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "event": "codex.task.completed",
        "privacy_mode": True,
        "session_id": event.get("session_id"),
        "delivery_id": stable_delivery_id(event),
        "occurred_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def make_activity_payload(session_id: Any) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "event": "codex.session.active",
        "session_id": session_id,
    }


def make_payload(event: Mapping[str, Any]) -> dict[str, Any]:
    cwd = str(event.get("cwd") or "")
    return {
        "schema_version": SCHEMA_VERSION,
        "event": "codex.task.completed",
        "occurred_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": {
            "session_id": event.get("session_id"),
            "turn_id": event.get("turn_id"),
            "model": event.get("model"),
            "project": Path(cwd).name if cwd else None,
            "cwd": cwd or None,
            "result": event.get("last_assistant_message"),
        },
    }


def media_manifest(payload, files):
    if files:
        payload = {**payload, "task_media_retry": True, "task_media": [{"name": f["name"], "size": f["size"]} for f in files]}
        if os.environ.get("CODEX_NOTIFY_PUBLIC_IMAGES") != "0" and any(task_media.is_image(f) for f in files):
            payload["task_media_public_images"] = True
        if os.environ.get("CODEX_NOTIFY_PUBLIC_VIDEOS") != "0" and any(not task_media.is_image(f) for f in files):
            payload["task_media_public_videos"] = True
    return payload


def start_media(url, payload, files, ack):
    if ack.get("media_upload") is True:
        if ack.get("media_provider") == "minimax":
            # Older servers only allocate slots for public images.
            images = payload.get("task_media_public_images") is True
            videos = payload.get("task_media_public_videos") is True and ack.get("media_public_videos") is True
            files = [{**f, "minimax": True} for f in files if (images if task_media.is_image(f) else videos)]
        if files:
            if ack.get("media_retry") is True:
                files = [dict(item, resumable=True) for item in files]
            task_media.start(url, ack["task_id"], files)
            return True
    return False


def post_json(url: str, payload: Mapping[str, Any], timeout: float = 7, request_id: str = "", source=None) -> int:
    if result_crypto.encrypted(url):
        try:
            payload = result_crypto.protect(projects.token_of(url), payload)
        except Exception:
            raise RuntimeError("结果加密失败，已停止投递") from None
        url = result_crypto.transport(url)
        files = []
    else:
        try:
            files = task_media.collect(url, payload, source)
        except Exception as exc:
            log('collection_failed', reason=reason(exc))
            files = []
    payload = media_manifest(payload, files)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "User-Agent": f"{PLUGIN_NAME}/0.1.0",
        "X-Codex-Event": str(payload.get("event") or "codex.task.completed"),
        "X-Codex-Payload": (
            "activity-minimal" if payload.get("event") == "codex.session.active"
            else "privacy-minimal" if payload.get("privacy_mode") is True
            else "hook-input" if payload.get("hook_event_name") == "Stop"
            else "normalized"
        ),
    }
    if request_id:
        headers["X-Codex-Resume-Request-Id"] = request_id
    elif os.environ.get("CODEX_REMOTE_RESUME_REQUEST_ID", "").strip():
        headers["X-Codex-Resume-Request-Id"] = os.environ["CODEX_REMOTE_RESUME_REQUEST_ID"].strip()
    if os.environ.get("CODEX_REMOTE_SOURCE_TASK_ID", "").strip():
        headers["X-Codex-Source-Task-Id"] = os.environ["CODEX_REMOTE_SOURCE_TASK_ID"].strip()
    request = Request(
        url,
        data=body,
        method="POST",
        headers=headers,
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            reply = response.read(4096)
    except Exception as exc:
        if files:
            log('delivery_error', reason=reason(exc), trace=files[0]['trace'])
        raise
    if status < 200 or status >= 300:
        raise RuntimeError(f"webhook returned HTTP {status}")
    if files:
        try:
            ack = json.loads(reply)
            log('delivery', status=status, enabled=ack.get('media_upload') is True,
                public=ack.get('media_provider') == 'minimax', trace=files[0]['trace'])
            if not start_media(url, payload, files, ack):
                log_delivery("media_skipped", payload, "Server did not enable media uploads")
        except Exception as exc:
            log('launch_error', reason=reason(exc))
            log_delivery("media_skipped", payload, "Media worker could not start")
    return status


def log_delivery(status: str, event: Mapping[str, Any], detail: str = "") -> None:
    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if not plugin_data:
        return
    try:
        directory = Path(plugin_data)
        directory.mkdir(parents=True, exist_ok=True)
        record = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": status,
            "session_id": event.get("session_id"),
            "turn_id": event.get("turn_id"),
            "detail": detail[:300],
        }
        with (directory / "deliveries.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main() -> int:
    event: Mapping[str, Any] = {}
    try:
        event = json.load(sys.stdin)
        event_name = event.get("hook_event_name")
        if event_name not in {"Stop", "UserPromptSubmit"}:
            return 0
        if event_name == "Stop" and event.get("stop_hook_active"):
            return 0

        routes = projects.load()
        route = projects.match(routes, event.get("cwd")) if routes else None
        url = route["webhook"] if route else configured_url()
        if not url:
            log_delivery("skipped", event, "webhook URL is not configured")
            return 0

        if event_name == "UserPromptSubmit":
            if not event.get("session_id"):
                log_delivery("skipped", event, "UserPromptSubmit did not include a session ID")
                return 0
            payload = make_activity_payload(event.get("session_id"))
        else:
            if is_privacy_url(url):
                payload = make_privacy_payload(event)
            elif not route and "--native" in sys.argv and not result_crypto.encrypted(url):
                # Preserve the original Stop payload for existing global integrations.
                payload = event
            else:
                payload = make_payload(event)
        default_timeout = "2" if event_name == "UserPromptSubmit" else "7"
        default_attempts = "1" if event_name == "UserPromptSubmit" else "2"
        timeout = float(os.environ.get("CODEX_NOTIFY_TIMEOUT", default_timeout))
        attempts = max(1, min(3, int(os.environ.get("CODEX_NOTIFY_ATTEMPTS", default_attempts))))
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                status = post_json(url, payload, timeout=timeout, source={"transcript_path": event.get("transcript_path")})
                log_delivery("sent", event, f"HTTP {status}")
                return 0
            except (HTTPError, URLError, OSError, RuntimeError) as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    time.sleep(0.5)
        raise last_error
    except Exception as exc:
        log_delivery("failed", event, reason(exc))
        print(f"Codex task notification failed: {reason(exc)}", file=sys.stderr)
    finally:
        hook_result()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
