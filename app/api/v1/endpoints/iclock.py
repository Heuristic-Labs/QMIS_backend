"""Public eSSL / ZKTeco ADMS endpoints (no JWT — devices speak plain HTTP).

Every request is written to the raw device request log (services.essl_request_log), including
rejected ones. Serials not in the allowed list get HTTP 403 on the handshake and on punch
uploads, so the device keeps its punches and retries instead of discarding them.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.services import essl_adms as adms
from app.services.essl_request_log import log_device_request

router = APIRouter(tags=["iclock"])

REJECTED_TEXT = "ERROR: Unknown device"


def _plain(text: str, status_code: int = 200) -> Response:
    return Response(content=text, media_type="text/plain", status_code=status_code)


def _serial_allowed(sn: str) -> bool:
    # allowed_serials() already drops the C3-200B access panel and other excluded serials.
    serial = str(sn or "").strip().upper()
    return bool(serial) and serial in adms.allowed_serials()


def _reply(
    db: Session,
    request: Request,
    sn: str,
    text: str,
    status_code: int = 200,
    body: bytes = b"",
    note: str = "",
) -> Response:
    log_device_request(
        db,
        method=request.method,
        path=request.url.path,
        query=request.url.query,
        body=body,
        sn=sn,
        status=status_code,
        note=note,
    )
    return _plain(text, status_code=status_code)


@router.get("/iclock/cdata")
@router.get("/iclock/cdata.aspx")
async def iclock_cdata_get(
    request: Request,
    db: Session = Depends(get_db),
    SN: str = Query(default=""),
    options: str = Query(default=""),
    pushver: str = Query(default=""),
    pushcommkey: str = Query(default=""),
) -> Response:
    _ = (options, pushver)  # accepted for protocol compatibility (e.g. pushver 2.4.1)
    if not _serial_allowed(SN):
        return _reply(db, request, SN, REJECTED_TEXT, 403, note="rejected: serial not in allowed list")
    expected = str(settings.essl_comm_key or "").strip()
    if expected and pushcommkey and pushcommkey != expected:
        return _reply(db, request, SN, "ERROR: Invalid Comm Key", 403, note="rejected: invalid comm key")
    return _reply(db, request, SN, adms.option_response(SN), note="handshake")


@router.post("/iclock/cdata")
@router.post("/iclock/cdata.aspx")
async def iclock_cdata_post(
    request: Request,
    db: Session = Depends(get_db),
    SN: str = Query(default=""),
    table: str = Query(default=""),
    Stamp: str = Query(default=""),
) -> Response:
    raw = await request.body()
    if not _serial_allowed(SN):
        return _reply(db, request, SN, REJECTED_TEXT, 403, raw, note="rejected: serial not in allowed list")
    table_name = (table or "").strip().upper()
    if table_name and table_name not in {"ATTLOG", "OPERLOG", "ATTPHOTO"}:
        return _reply(db, request, SN, "OK", body=raw, note=f"ignored table {table_name}")
    if table_name in {"OPERLOG", "ATTPHOTO"}:
        # Acknowledge without storing photos/op logs for now.
        return _reply(db, request, SN, "OK", body=raw, note=f"ignored table {table_name}")
    try:
        result = adms.ingest_attlog(db, sn=SN, body=raw, stamp=Stamp)
    except Exception:
        db.rollback()
        # No "OK": the device keeps the punches and resends them.
        log_device_request(
            db, method=request.method, path=request.url.path, query=request.url.query,
            body=raw, sn=SN, status=500, note="ingest failed",
        )
        raise
    note = f"attlog accepted={result.get('accepted', 0)} stored={result.get('rawStored', 0)}"
    if result.get("error"):
        note += f" error={result['error']}"
    return _reply(db, request, SN, result.get("okText") or "OK: 0", body=raw, note=note)


@router.get("/iclock/getrequest")
@router.get("/iclock/getrequest.aspx")
async def iclock_getrequest(
    request: Request,
    db: Session = Depends(get_db),
    SN: str = Query(default=""),
) -> Response:
    # No pending remote commands yet — keep devices happy.
    return _reply(db, request, SN, "OK", note="poll")
