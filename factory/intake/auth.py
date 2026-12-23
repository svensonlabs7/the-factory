"""The trigger's signature: how a request is signed (send.py) and what the adapter accepts."""

import hashlib
import hmac
import os
import time
from pathlib import Path

from fastapi import HTTPException
from starlette.datastructures import Headers

REPLAY_WINDOW = 300  # a request is valid within this many seconds of its own timestamp, before or after


def signature(body: bytes, timestamp: str, secret: str) -> str:
    """X-Hub-Signature-256: the HMAC of "<timestamp>.<body>"."""
    return "sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def _replayed(signed: str, timestamp: int, replay_dir: Path) -> bool:
    """Remember a verified signature until its request goes stale. True if it was already used.
    One file per signature, so the memory survives a restart and the create is atomic. The file's mtime is the
    request's own timestamp, so it is pruned exactly when the request stops being valid, even a future-dated one."""
    cutoff = time.time() - REPLAY_WINDOW
    for seen in replay_dir.iterdir():
        if seen.stat().st_mtime < cutoff:
            seen.unlink(missing_ok=True)
    record = replay_dir / signed.removeprefix("sha256=")
    try:
        record.touch(exist_ok=False)
    except FileExistsError:
        return True
    os.utime(record, (timestamp, timestamp))
    return False


def authenticate(body: bytes, headers: Headers, secrets: list[str], replay_dir: Path) -> None:
    """Reject a request unless it is signed, fresh and new. The order matters: nothing is recorded for a request
    that is not validly signed, so a stranger cannot fill the replay store."""
    timestamp, signed = headers.get("X-Factory-Timestamp", ""), headers.get("X-Hub-Signature-256", "")
    # As bytes, since compare_digest raises on a str that is not ASCII.
    if not any(hmac.compare_digest(signature(body, timestamp, secret).encode(), signed.encode()) for secret in secrets):
        raise HTTPException(status_code=401, detail="Invalid signature")
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > REPLAY_WINDOW:
        raise HTTPException(status_code=401, detail="Stale request")
    if _replayed(signed, int(timestamp), replay_dir):
        raise HTTPException(status_code=401, detail="Replayed request")
