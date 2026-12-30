"""Admin/HR controls for eSSL biometric: status, devices, mappings, CSV import."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Body, Depends, File, Header, Query, UploadFile
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.deps import get_current_user, permission_codes_for, require_any, role_code_for
from app.models import User
from app.services import essl_adms as adms
from app.services.audit import write_audit
from app.services.errors import fail

router = APIRouter(prefix="/api/v1/essl", tags=["essl"])


_LEADERSHIP_ROLES = frozenset({"director", "jointdirector", "principal", "managing_director"})


def _allowed_audience(db: Session, user: User, requested: str) -> str:
    """Clamp the dashboard audience to the caller: HR/admin see all, leadership director/teacher, others teacher."""
    want = str(requested or "admin").strip().lower()
    if "hr.read" in set(permission_codes_for(db, user)):
        return want
    if role_code_for(db, user) in _LEADERSHIP_ROLES and want in {"director", "managingdirector", "md", "teacher", "coordinator"}:
        return want
    return "teacher"



@router.get("/status")
def essl_status(
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.read")),
) -> dict:
    _ = user
    return adms.status_snapshot(db)


@router.get("/devices")
def essl_devices(
    user: User = Depends(require_any("hr.read")),
) -> list[dict]:
    _ = user
    return [dict(d) for d in adms.KNOWN_DEVICES]


def _audit_mapping(db: Session, user: User, action: str, details: str) -> None:
    write_audit(
        db,
        action=action,
        entity_type="essl_mapping",
        entity_id="MAPPINGS",
        actor_id=user.id,
        campus_id=user.campus_id,
        details=details[:500],
    )


@router.get("/mappings")
def essl_mappings(
    q: str = "",
    status: str = "",
    kind: str = "",
    page: int | None = Query(default=None),
    pageSize: int = Query(default=25),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.read")),
) -> list[dict] | dict:
    _ = user
    return adms.list_enriched_mappings(db, q=q, status=status, kind=kind, page=page, page_size=pageSize)


@router.put("/mappings")
def essl_put_mappings(
    body: list[dict[str, Any]] | dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.write")),
    validateErp: bool = True,
) -> dict:
    rows = body if isinstance(body, list) else body.get("mappings") or []
    if not isinstance(rows, list):
        fail(400, "validation_error", "Send a list of mappings or {mappings: [...]}.")
    campus_id = adms.resolve_campus_id(db)
    result = adms.save_mappings(db, campus_id, rows, require_existing_erp=validateErp)
    reconcile = adms.reconcile_stored_punches(db, campus_id, actor_id=user.id)
    _audit_mapping(db, user, "ESSL_MAPPINGS_SAVED", f"accepted={result.get('accepted')} rejected={len(result.get('rejected') or [])}")
    db.commit()
    result["reconcile"] = reconcile
    return result


@router.post("/mappings/pin")
def essl_map_pin(
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.write")),
) -> dict:
    """Map one device PIN to an authorized ERP employee or student. Never guesses."""
    pin = str(body.get("deviceUserId") or body.get("pin") or "").strip()
    erp = str(body.get("erpCode") or body.get("employeeId") or body.get("admissionNumber") or "").strip()
    kind = str(body.get("kind") or "Staff").strip() or "Staff"
    if not pin or not erp:
        fail(400, "validation_error", "deviceUserId and erpCode are required.")
    campus_id = adms.resolve_campus_id(db)
    check = adms.validate_erp_code(db, campus_id, kind, erp)
    if not check.get("ok"):
        fail(400, "erp_not_found", "Select an existing ERP employee or student.")
    result = adms.save_mappings(
        db,
        campus_id,
        [
            {
                "deviceUserId": pin,
                "erpCode": erp,
                "kind": check.get("kind") or kind,
                "name": check.get("name") or "",
                "deviceSerial": str(body.get("deviceSerial") or "").strip(),
            }
        ],
        require_existing_erp=True,
    )
    if result.get("rejected"):
        fail(409, "mapping_conflict", str(result["rejected"][0].get("reason") or "mapping_conflict"))
    reconcile = adms.reconcile_stored_punches(db, campus_id, actor_id=user.id, pin=pin)
    _audit_mapping(db, user, "ESSL_PIN_MAPPED", f"pin={pin} erp={erp}")
    db.commit()
    result["reconcile"] = reconcile
    return result


@router.post("/mappings/reconcile")
def essl_reconcile_mappings(
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.write")),
) -> dict:
    """Re-apply verified mappings to stored punches. Raw punch facts stay intact."""
    campus_id = adms.resolve_campus_id(db)
    result = adms.reconcile_stored_punches(db, campus_id, actor_id=user.id)
    _audit_mapping(db, user, "ESSL_MAPPINGS_RECONCILED", f"updatedRaw={result.get('updatedRaw')}")
    db.commit()
    return result


@router.get("/mappings/report")
def essl_mapping_report(
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.read")),
) -> dict:
    _ = user
    return adms.mapping_report(db)


@router.get("/mappings/unmapped")
def essl_unmapped_pins(
    q: str = "",
    serial: str = "",
    page: int = Query(default=1),
    pageSize: int = Query(default=25),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.read")),
) -> dict:
    _ = user
    return adms.list_unmapped_pins(db, q=q, serial=serial, page=page, page_size=pageSize)


@router.get("/mapping-candidates")
def essl_mapping_candidates(
    kind: str = "Staff",
    q: str = "",
    page: int = Query(default=1),
    pageSize: int = Query(default=25),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.read")),
) -> dict:
    _ = user
    return adms.list_mapping_candidates(db, kind=kind, q=q, page=page, page_size=pageSize)


@router.get("/punches")
def essl_punches(
    q: str = "",
    mappingStatus: str = "",
    date: str = "",
    serial: str = "",
    page: int = Query(default=1),
    pageSize: int = Query(default=25),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.read")),
) -> dict:
    _ = user
    return adms.list_raw_punches(
        db,
        q=q,
        mapping_status=mappingStatus,
        date=date,
        serial=serial,
        page=page,
        page_size=pageSize,
    )


@router.get("/day-status")
def essl_day_status(
    q: str = "",
    mappingStatus: str = "",
    date: str = "",
    page: int = Query(default=1),
    pageSize: int = Query(default=25),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.read")),
) -> dict:
    _ = user
    return adms.list_day_status(
        db,
        q=q,
        mapping_status=mappingStatus,
        date=date,
        page=page,
        page_size=pageSize,
    )


@router.get("/dashboard-summary")
def essl_dashboard_summary(
    audience: str = "admin",
    db: Session = Depends(get_db),
    user: User = Depends(require_any("ops.read", "attendance.write", "hr.read")),
) -> dict:
    """Biometric KPI snapshot for ERP dashboards. Does not finalize attendance marks.

    The requested ``audience`` is only a hint: it is clamped to what the caller's role may see, so a
    teacher cannot request the school-wide admin/HR view.
    """
    return adms.dashboard_summary(db, audience=_allowed_audience(db, user, audience))


@router.post("/mappings/import-csv")
async def essl_import_mappings_csv(
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.write")),
    file: UploadFile = File(...),
    validateErp: bool = True,
) -> dict:
    """CSV mapping import: biometric PIN → ERP employee/student code. Preserves raw punches."""
    _ = user
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="replace")
    if not text.strip():
        fail(400, "validation_error", "CSV file is empty.")
    campus_id = adms.resolve_campus_id(db)
    result = adms.import_mappings_csv_text(
        db, campus_id, text, require_existing_erp=validateErp
    )
    result["reconcile"] = adms.reconcile_stored_punches(db, campus_id, actor_id=user.id)
    _audit_mapping(db, user, "ESSL_MAPPINGS_IMPORTED", f"imported={result.get('importedRows')} saved={result.get('saved')}")
    db.commit()
    return result


@router.post("/import-csv")
async def essl_import_csv(
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.write")),
    file: UploadFile = File(...),
) -> dict:
    """Option A path: upload eTimeTrackLite Log Records Excel/CSV export."""
    _ = user
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="replace")
    if not text.strip():
        fail(400, "validation_error", "CSV file is empty.")
    campus_id = adms.resolve_campus_id(db)
    result = adms.import_csv_text(db, campus_id, text)
    return result


@router.post("/ingest-attlog")
async def essl_ingest_attlog_manual(
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.write")),
    body: dict[str, Any] = Body(...),
) -> dict:
    """Manual ATTLOG paste for lab / pilot without pointing a device yet."""
    _ = user
    sn = str(body.get("serial") or body.get("SN") or "").strip()
    payload = body.get("attlog") or body.get("body") or ""
    if not sn or not payload:
        fail(400, "validation_error", "serial and attlog are required.")
    if not adms.adms_enabled():
        fail(503, "essl_disabled", "Enable ESSL_ADMS_ENABLED or RFID_IMPORT_ENABLED first.")
    return adms.ingest_attlog(db, sn=sn, body=str(payload))


# ---------------------------------------------------------------------------
# On-site eTimeTrackLite sync agent (tools/essl-sync-agent). No user JWT: the agent runs
# unattended on a school PC and authenticates with ESSL_AGENT_TOKEN.
# ---------------------------------------------------------------------------


def require_agent_token(x_essl_agent_token: str = Header(default="")) -> None:
    expected = str(settings.essl_agent_token or "").strip()
    if not expected:
        fail(503, "essl_agent_disabled", "Set ESSL_AGENT_TOKEN on the server to enable the sync agent.")
    if not hmac.compare_digest(x_essl_agent_token.strip().encode(), expected.encode()):
        fail(401, "invalid_agent_token", "Invalid or missing X-ESSL-Agent-Token header.")


@router.post("/agent/heartbeat", dependencies=[Depends(require_agent_token)])
def essl_agent_heartbeat(
    body: dict[str, Any] = Body(default_factory=dict),
    db: Session = Depends(get_db),
) -> dict:
    campus_id = adms.resolve_campus_id(db)
    agent_id = str(body.get("agentId") or "agent")
    adms.record_agent_heartbeat(db, campus_id, agent_id, info=body.get("info") or {})
    return {
        "ok": True,
        "allowedSerials": sorted(adms.allowed_serials()),
        "maxBatch": adms.AGENT_MAX_BATCH,
    }


@router.post("/agent/punches", dependencies=[Depends(require_agent_token)])
def essl_agent_punches(
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
) -> dict:
    punches = body.get("punches")
    if not isinstance(punches, list):
        fail(400, "validation_error", "punches must be a list.")
    if len(punches) > adms.AGENT_MAX_BATCH:
        fail(413, "batch_too_large", f"Send at most {adms.AGENT_MAX_BATCH} punches per request.")
    campus_id = adms.resolve_campus_id(db)
    result = adms.ingest_agent_punches(db, campus_id, punches)
    adms.record_agent_heartbeat(db, campus_id, str(body.get("agentId") or "agent"), batch=result)
    return result


@router.post("/agent/users", dependencies=[Depends(require_agent_token)])
def essl_agent_users(
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
) -> dict:
    users = body.get("users")
    if not isinstance(users, list):
        fail(400, "validation_error", "users must be a list.")
    campus_id = adms.resolve_campus_id(db)
    return adms.save_agent_directory(db, campus_id, str(body.get("agentId") or "agent"), users)


@router.get("/directory")
def essl_directory(
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hr.read")),
) -> dict:
    """eTimeTrackLite user list uploaded by the agent — reference for building mappings."""
    _ = user
    campus_id = adms.resolve_campus_id(db)
    rec = adms._get_ops(db, campus_id, adms.DIRECTORY_COLLECTION, "DIRECTORY")
    return dict(rec.body) if rec and rec.body else {"users": [], "updatedAt": None}
