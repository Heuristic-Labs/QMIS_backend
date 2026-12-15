"""Raw log of eSSL/ZKTeco /iclock device requests, for debugging the device pilot.

Stores method, path, query string, the first 10 KB of the body, the response status and a note.
Never stores request headers. The device Comm Key in the query string is redacted. Rows older than
ESSL_REQUEST_LOG_RETENTION_DAYS are deleted at startup and then at most once an hour.
"""

from __future__ import annotations

import logging
import re
import time as _time
from datetime import datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import EsslDeviceRequest
from app.models.base import utcnow

log = logging.getLogger("uvicorn.error")

MAX_BODY_BYTES = 10 * 1024
_PURGE_EVERY_SECONDS = 3600
_last_purge_monotonic: float | None = None
_COMMKEY = re.compile(r"(?i)(pushcommkey=)[^&]*")


def _retention_days() -> int:
    return max(1, int(settings.essl_request_log_retention_days or 14))


def purge_old_requests(db: Session, now: datetime | None = None) -> int:
    """Delete log rows older than the retention window. Returns rows deleted."""
    cutoff = (now or utcnow()) - timedelta(days=_retention_days())
    result = db.execute(delete(EsslDeviceRequest).where(EsslDeviceRequest.received_at < cutoff))
    db.commit()
    return int(result.rowcount or 0)


def purge_at_startup() -> None:
    from app.core.database import SessionLocal

    global _last_purge_monotonic
    db = SessionLocal()
    try:
        deleted = purge_old_requests(db)
        _last_purge_monotonic = _time.monotonic()
        if deleted:
            log.info("Purged %d eSSL device request log rows", deleted)
    except Exception:  # noqa: BLE001 — table may not exist yet on an un-migrated DB
        db.rollback()
        log.warning("eSSL device request log purge skipped", exc_info=True)
    finally:
        db.close()


def _maybe_purge(db: Session) -> None:
    global _last_purge_monotonic
    now = _time.monotonic()
    if _last_purge_monotonic is not None and now - _last_purge_monotonic < _PURGE_EVERY_SECONDS:
        return
    _last_purge_monotonic = now
    purge_old_requests(db)


def log_device_request(
    db: Session,
    *,
    method: str,
    path: str,
    query: str,
    body: bytes = b"",
    sn: str = "",
    status: int,
    note: str = "",
) -> None:
    """Best effort: a logging failure must never change what the device receives."""
    try:
        db.add(
            EsslDeviceRequest(
                method=method[:8],
                path=path[:200],
                query_string=_COMMKEY.sub(r"\1***", query or "")[:1000],
                device_sn=(sn or "").strip()[:64],
                body=(body or b"")[:MAX_BODY_BYTES].decode("utf-8", errors="replace"),
                body_bytes=len(body or b""),
                response_status=int(status),
                note=(note or "")[:200],
            )
        )
        db.commit()
        _maybe_purge(db)
    except Exception:  # noqa: BLE001
        db.rollback()
        log.warning("Could not write eSSL device request log", exc_info=True)
