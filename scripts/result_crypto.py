"""V3/V4 result encryption. A non-HTTP local URL makes legacy uploaders fail closed."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import uuid
import zlib

PREFIX = "codex+"
KEY = re.compile(r"[A-Za-z0-9_-]{43}")


def encrypted(url):
    return url.startswith(PREFIX)


def transport(url):
    return url[len(PREFIX):] if encrypted(url) else url


def directory(token):
    return Path.home() / ".codex" / "result-keys" / hashlib.sha256(token.encode()).hexdigest()


def save(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as stream:
        json.dump(value, stream)
    os.replace(stream.name, path)


def box(**data):
    try:
        output = subprocess.run(["node", str(Path(__file__).with_name("box.cjs"))],
            input=json.dumps(data).encode(), capture_output=True, check=True, timeout=8)
        return json.loads(output.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError("本地加密失败，请检查 Node.js 18+ 和绑定密钥，已停止投递") from None


def qr_png(modules):
    # 8-bit grayscale, 4 modules of quiet zone on each side.
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    size = (len(modules) + 8) * 10
    blank = [False] * len(modules)
    rows = [blank] * 4 + modules + [blank] * 4
    pixels = b"".join((b"\0" + b"".join((b"\0" if cell else b"\xff") * 10
                      for cell in [False] * 4 + row + [False] * 4)) * 10 for row in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


def begin(code, scope, mode):
    if not KEY.fullmatch(code) or mode not in ("notify", "remote"):
        raise ValueError("无效的加密邀请")
    pair = box(action="pair", code=code, scope=scope, mode=mode)
    png = qr_png(pair.pop("modules"))
    return pair, png


def finish(token, code, scope, mode, pair, reply):
    phone = reply.get("phone", "")
    message = ":".join(["codex-project", "3", code, pair["desktop"], scope, mode, phone])
    proof = hmac.new(base64.urlsafe_b64decode(pair["secret"] + "="), message.encode(), "sha256").hexdigest()
    if not KEY.fullmatch(phone) or not hmac.compare_digest(proof, reply.get("proof", "")):
        raise ValueError("手机公钥校验失败，未绑定")
    keys = dict(phone=phone, desktop=pair["desktop"], privateKey=pair["privateKey"])
    box(action="seal", message={"test": True}, **keys)
    save(directory(token) / "binding.json", dict(keys=keys, hook_id=str(uuid.UUID(reply["id"])),
                                                 index_key=os.urandom(32).hex()))


def opaque(binding, field, value):
    return hmac.new(bytes.fromhex(binding["index_key"]), (field + ":" + value).encode(), "sha256").hexdigest()


def protect(token, payload):
    folder = directory(token)
    binding = json.loads((folder / "binding.json").read_text())
    if payload.get("event") == "codex.session.active":
        return {"event": payload["event"], "session_id": opaque(binding, "session", payload["session_id"])}
    if payload.get("event") != "codex.task.completed":
        raise ValueError("无法加密此事件")
    task = payload["task"]
    session, cwd = task.get("session_id"), task.get("cwd")
    metadata = {"session_id": opaque(binding, "session", session) if session else None,
                "turn_id": opaque(binding, "turn", task.get("turn_id") or payload["occurred_at"]), "cwd": None}
    if session and cwd:
        metadata["cwd"] = opaque(binding, "cwd", json.dumps([session, cwd]))
        save(folder / metadata["cwd"], dict(session_id=session, cwd=cwd))
    message = dict(context=metadata, hook_id=binding["hook_id"], task=task)
    envelope = box(action="seal", message=message, **binding["keys"])
    return {"event": payload["event"], "occurred_at": payload["occurred_at"],
            "task": metadata, "encryption": envelope}


def resolve(token, job):
    folder = directory(token)
    binding = json.loads((folder / "binding.json").read_text())
    if not re.fullmatch("[0-9a-f]{64}", job.get("cwd") or ""):
        raise ValueError("无效的会话目录")
    local = json.loads((folder / job["cwd"]).read_text())
    session, cwd = local["session_id"], local["cwd"]
    if (job.get("session_id") != opaque(binding, "session", session)
            or job["cwd"] != opaque(binding, "cwd", json.dumps([session, cwd]))):
        raise ValueError("会话信息不匹配")
    return dict(job, session_id=session, cwd=cwd)


def load_binding(token):
    try:
        binding = json.loads((directory(token) / "binding.json").read_text())
        uuid.UUID(binding["hook_id"])
        if not KEY.fullmatch(binding["keys"]["phone"]) or len(bytes.fromhex(binding["index_key"])) != 32:
            raise ValueError()
        box(action="seal", message={}, **binding["keys"])
        return binding
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("电脑缺少原绑定的有效密钥，无法恢复，未重置连接") from None


def new_binding():
    return dict(box(action="keys"), index_key=os.urandom(32).hex())


def transfer_qr(invite):
    purpose = "restore" if invite["restore"] else "new"
    if not KEY.fullmatch(invite["code"]):
        raise ValueError("无效的配对码")
    temp = box(action="transfer", code=invite["code"], scope=invite["scope"],
               mode=invite["mode"], purpose=purpose)
    png = qr_png(temp.pop("modules"))
    return temp, png


def wrap(binding, invite, temp, claim):
    phone = claim["phone"]
    purpose = "restore" if invite["restore"] else "new"
    key_id = binding["keys"]["phone"]
    context = ":".join(["codex-project", "4", invite["code"], temp["desktop"], invite["scope"],
                        invite["mode"], purpose, key_id, phone])
    secret = base64.urlsafe_b64decode(temp["secret"] + "=")
    proof = hmac.new(secret, context.encode(), "sha256").hexdigest()
    if not KEY.fullmatch(phone) or not hmac.compare_digest(proof, claim["proof"]):
        raise ValueError("临时公钥验证失败，未发送解密密钥")
    receipt = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
    payload = dict(context=context, receipt=receipt, hook_id=binding.get("hook_id"),
                   keys=box(action="export", binding=binding))
    sealed = box(action="seal", privateKey=temp["privateKey"], desktop=temp["desktop"],
                 phone=phone, message=payload)
    return dict(phone=phone, receipt_hash=hashlib.sha256(receipt.encode()).hexdigest(),
                packet=dict(nonce=sealed["nonce"], ciphertext=sealed["ciphertext"])), receipt
