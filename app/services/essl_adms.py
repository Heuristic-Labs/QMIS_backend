"""eSSL / ZKTeco ADMS (iClock) punch ingest → campus biometric-attendance.

Devices push ATTLOG to /iclock/cdata. We store immutable raw punches, roll them into
day rows the attendance sync already understands, and resolve device User IDs via a
JSON mapping file (filled from the school ask sheet).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from datetime import date, datetime, time
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.models import Campus, HrEmployee, OpsRecord, Student
from app.models.base import utcnow

log = logging.getLogger("uvicorn.error")

PUNCH_COLLECTION = "biometric-attendance"
RAW_COLLECTION = "biometric-raw"
MAPPINGS_COLLECTION = "essl-user-mappings"
ERROR_COLLECTION = "biometric-ingest-errors"

# Access panel — never treat as attendance punch source.
EXCLUDED_SERIALS = frozenset({"C3-200B", "C3200B"})

# Known campus machines from school eTimeTrackLite / ask sheet (LAN IP filled later).
KNOWN_DEVICES: tuple[dict, ...] = (
    {"name": "GATE1", "serial": "BJ2C193960454", "location": "Main gate", "attendance": True},
    {"name": "GATE2", "serial": "BJ2C221760806", "location": "Main gate", "attendance": True},
    {"name": "FRONT1", "serial": "BJ2C221860421", "location": "Front entry/exit", "attendance": True},
    {"name": "FRONT 2", "serial": "BJ2C221860416", "location": "Front entry/exit", "attendance": True},
    {"name": "FRONT 3", "serial": "BJ2C221860418", "location": "Front entry/exit", "attendance": True},
    {"name": "F1OUT", "serial": "BJ2C225060469", "location": "Front entry/exit", "attendance": True},
    {"name": "SOUT", "serial": "BJ2C225060468", "location": "Front entry/exit", "attendance": True},
    {"name": "THRID OUT", "serial": "BJ2C225060461", "location": "Front entry/exit", "attendance": True},
    {"name": "GROUNDSTAGE1", "serial": "BJ2C221760811", "location": "Ground stage", "attendance": True},
    {"name": "GROUNDSTAGE2", "serial": "BJ2C221860952", "location": "Ground stage", "attendance": True},
    {"name": "SWIMMINGPOOL", "serial": "BJ2C221860959", "location": "Swimming pool", "attendance": True},
    {"name": "SWIM CHILD", "serial": "BJ2C225060901", "location": "Swimming pool", "attendance": True},
    {"name": "Staff", "serial": "BJ2C225060891", "location": "Staff", "attendance": True, "pilot": True},
    # School-discovered UUC attendance machines (29 Dec 2026). Unknown serials stay rejected.
    {"name": "UUC-0037", "serial": "UUC2244700037", "location": "Campus", "attendance": True},
    {"name": "UUC-0021", "serial": "UUC2244200021", "location": "Campus", "attendance": True},
    {"name": "UUC-0005", "serial": "UUC2244200005", "location": "Campus", "attendance": True},
    {"name": "UUC-0023", "serial": "UUC2244200023", "location": "Campus", "attendance": True},
    {"name": "UUC-0050", "serial": "UUC2244700050", "location": "Campus", "attendance": True},
    {"name": "UUC-0062", "serial": "UUC2244700062", "location": "Campus", "attendance": True},
)

# Do not seed guessed school names. Unknown PINs stay unresolved until HR/Admin maps them.
SEED_MAPPINGS: tuple[dict, ...] = ()

# Old pilot seed names that must never be shown as identities.
LEGACY_SEED_NAMES: dict[str, str] = {
    "3": "Shalini Muruga Pandian",
    "79": "Josephine Anne Sheebha Aruldass",
    "80": "Vaiyapuri Gurusamy",
    "81": "Aravinda Pandian.S",
    "82": "K.Rajalakshmi",
    "86": "Muthukumar",
    "88": "Alangaram.A",
    "89": "Chandralekha.R",
    "101": "S.Aarthy",
    "104": "Kalpana.K",
}

_STATUS_IN = {"0", "4"}
_STATUS_OUT = {"1", "5"}


def adms_enabled() -> bool:
    return bool(settings.essl_adms_enabled or settings.rfid_import_enabled)


def allowed_serials() -> set[str]:
    raw = str(settings.essl_allowed_serials or "").strip()
    if raw:
        serials = {s.strip().upper() for s in raw.split(",") if s.strip()}
    else:
        serials = {d["serial"].upper() for d in KNOWN_DEVICES}
    return {s for s in serials if s not in EXCLUDED_SERIALS and not s.startswith("C3-")}


def device_by_serial(sn: str) -> dict | None:
    key = str(sn or "").strip().upper()
    for d in KNOWN_DEVICES:
        if d["serial"].upper() == key:
            return dict(d)
    return None


def _fn_cutoff() -> time:
    text = str(settings.essl_fn_cutoff or "12:00").strip()
    try:
        hour, minute = [int(p) for p in text.split(":")[:2]]
        return time(hour, minute)
    except (ValueError, TypeError):
        return time(12, 0)


def resolve_campus_id(db: Session) -> UUID:
    configured = str(settings.essl_campus_id or "").strip()
    if configured:
        try:
            return UUID(configured)
        except ValueError:
            log.warning("ESSL_CAMPUS_ID is not a valid UUID; falling back to default campus")
    campus = db.scalar(select(Campus).where(Campus.code == "QMIS-MDU"))
    if campus is None:
        campus = db.scalar(select(Campus).order_by(Campus.created_at.asc()))
    if campus is None:
        raise RuntimeError("No campus available for eSSL punch ingest")
    return campus.id


def parse_attlog_line(line: str) -> dict | None:
    """PIN \\t DateTime \\t Status \\t VerifyType \\t WorkCode ...

    Empty Status/Direction is kept empty. Consecutive tabs must not collapse,
    or a blank direction plus verify type 1 would be read as Out.
    """
    text = (line or "").strip()
    if not text:
        return None
    if "\t" in text:
        parts = [part.strip() for part in text.split("\t")]
    else:
        parts = [part.strip() for part in re.split(r",+", text)]
    if len(parts) < 2:
        return None
    pin = parts[0].strip()
    stamp = parts[1].strip()
    try:
        when = datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            when = datetime.fromisoformat(stamp.replace("Z", ""))
        except ValueError:
            return None
    status = parts[2].strip() if len(parts) > 2 else ""
    verify = parts[3].strip() if len(parts) > 3 else ""
    direction = "In" if status in _STATUS_IN else "Out" if status in _STATUS_OUT else ""
    return {
        "deviceUserId": pin,
        "punchedAt": when,
        "date": when.date().isoformat(),
        "clock": when.strftime("%H:%M"),
        "statusCode": status,
        "direction": direction,
        "verifyType": verify,
    }


def effective_direction(body: dict | None) -> str:
    """Return In, Out, or blank. Never invent Out from a missing direction."""
    row = body or {}
    raw_line = str(row.get("rawLine") or "").strip()
    if raw_line:
        parsed = parse_attlog_line(raw_line)
        if parsed is not None:
            return str(parsed.get("direction") or "")
    stored = str(row.get("direction") or "").strip()
    if stored in {"In", "Out"}:
        return stored
    return ""


def parse_attlog_body(body: str | bytes) -> tuple[list[dict], list[dict]]:
    """Return (parsed punches, invalid line diagnostics)."""
    if isinstance(body, bytes):
        text = body.decode("utf-8", errors="replace")
    else:
        text = body or ""
    rows: list[dict] = []
    invalid: list[dict] = []
    for idx, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), start=1):
        if not line.strip():
            continue
        parsed = parse_attlog_line(line)
        if parsed:
            parsed["rawLine"] = line.strip()
            rows.append(parsed)
        else:
            invalid.append({"line": idx, "reason": "invalid_attlog_line", "preview": line.strip()[:80]})
    return rows, invalid


def validate_erp_code(db: Session, campus_id: UUID, kind: str, erp_code: str) -> dict:
    """Confirm ERP code exists. Never invent codes."""
    code = str(erp_code or "").strip()
    if not code:
        return {"ok": False, "reason": "empty_erp_code"}
    kind_l = str(kind or "Staff").strip().lower()
    if kind_l in {"student", "pupil"}:
        found = db.scalar(
            select(Student).where(Student.campus_id == campus_id, Student.admission_number == code)
        )
        if found is None:
            return {"ok": False, "reason": "student_not_found", "erpCode": code}
        return {"ok": True, "kind": "Student", "erpCode": code, "name": str(found.full_name or "").strip()}
    found = db.scalar(
        select(HrEmployee).where(HrEmployee.campus_id == campus_id, HrEmployee.employee_code == code)
    )
    if found is None:
        return {"ok": False, "reason": "employee_not_found", "erpCode": code}
    return {
        "ok": True,
        "kind": "Staff",
        "erpCode": code,
        "name": f"{found.first_name} {found.last_name}".strip(),
    }


def resolve_mapping(mappings: dict[str, dict], *, serial: str, pin: str) -> dict:
    """Prefer Device SN + PIN, then PIN-only."""
    pin_key = str(pin or "").strip()
    sn_key = f"{str(serial or '').strip().upper()}::{pin_key}"
    if sn_key in mappings:
        return dict(mappings[sn_key])
    if pin_key in mappings:
        return dict(mappings[pin_key])
    # Also allow rows stored with deviceSerial field matching this SN.
    for row in mappings.values():
        if str(row.get("deviceUserId") or "").strip() != pin_key:
            continue
        row_sn = str(row.get("deviceSerial") or "").strip().upper()
        if not row_sn or row_sn == str(serial or "").strip().upper():
            return dict(row)
    return {}


def _mappings_path() -> Path:
    root = Path(settings.upload_dir)
    root.mkdir(parents=True, exist_ok=True)
    return root / "essl_user_mappings.json"


def _mapping_index_key(row: dict) -> str:
    uid = str(row.get("deviceUserId") or "").strip()
    sn = str(row.get("deviceSerial") or "").strip().upper()
    if sn and uid:
        return f"{sn}::{uid}"
    return uid


def _is_legacy_seed_identity(pin: str, name: str) -> bool:
    expected = LEGACY_SEED_NAMES.get(str(pin or "").strip())
    return bool(expected) and str(name or "").strip() == expected


def _sanitize_mapping_row(row: dict) -> dict | None:
    uid = str(row.get("deviceUserId") or "").strip()
    if not uid:
        return None
    erp = str(row.get("erpCode") or row.get("employeeId") or row.get("admissionNumber") or "").strip()
    name = str(row.get("name") or "").strip()
    department = str(row.get("department") or row.get("class") or "").strip()
    if not erp and _is_legacy_seed_identity(uid, name):
        # Drop guessed seed identities. The PIN stays unresolved in the punch queue.
        return None
    if not erp and _is_legacy_seed_identity(uid, name) is False and name in LEGACY_SEED_NAMES.values():
        name = ""
        department = ""
    return {
        "deviceUserId": uid,
        "deviceSerial": str(row.get("deviceSerial") or "").strip().upper(),
        "name": name if erp or not _is_legacy_seed_identity(uid, name) else "",
        "kind": str(row.get("kind") or row.get("role") or "Staff").strip() or "Staff",
        "erpCode": erp,
        "department": department if erp or name else "",
    }


def _saved_mapping_rows(db: Session | None = None, campus_id: UUID | None = None) -> list[dict]:
    """Persisted mappings only. Seed identities are never injected."""
    rows: list[dict] = []
    path = _mappings_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            rows.extend(data if isinstance(data, list) else data.get("mappings", []) or [])
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Could not read eSSL mappings file: %s", exc)
    if db is not None and campus_id is not None:
        rec = db.scalar(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == MAPPINGS_COLLECTION,
                OpsRecord.public_id == "MAPPINGS",
            )
        )
        if rec and isinstance(rec.body, dict):
            rows = list(rec.body.get("mappings") or []) or rows
    cleaned: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        item = _sanitize_mapping_row(row if isinstance(row, dict) else {})
        if not item:
            continue
        key = _mapping_index_key(item)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(item)
    return cleaned


def load_mappings(db: Session | None = None, campus_id: UUID | None = None) -> dict[str, dict]:
    """Index by PIN and optional DeviceSN::PIN. Saved rows only — no guessed seed names."""
    by_id: dict[str, dict] = {}
    for row in _saved_mapping_rows(db, campus_id):
        uid = row["deviceUserId"]
        by_id[uid] = dict(row)
        sn_key = _mapping_index_key(row)
        if sn_key != uid:
            by_id[sn_key] = dict(row)
    return by_id


def _persist_mappings(db: Session, campus_id: UUID, cleaned: list[dict]) -> None:
    path = _mappings_path()
    path.write_text(json.dumps(cleaned, indent=2), encoding="utf-8")
    body = {"id": "MAPPINGS", "mappings": cleaned, "updatedAt": utcnow().isoformat()}
    found = db.scalar(
        select(OpsRecord).where(
            OpsRecord.campus_id == campus_id,
            OpsRecord.collection == MAPPINGS_COLLECTION,
            OpsRecord.public_id == "MAPPINGS",
        )
    )
    if found is None:
        db.add(OpsRecord(campus_id=campus_id, collection=MAPPINGS_COLLECTION, public_id="MAPPINGS", body=body))
    else:
        found.body = body
        found.updated_at = utcnow()
        flag_modified(found, "body")
    db.flush()


def save_mappings(
    db: Session,
    campus_id: UUID,
    mappings: list[dict],
    *,
    require_existing_erp: bool = True,
    merge_existing: bool = True,
) -> dict:
    """Save PIN mappings. Existing verified identities are kept unless the same ERP is resent."""
    existing_rows = _saved_mapping_rows(db, campus_id) if merge_existing else []
    by_key = {_mapping_index_key(row): dict(row) for row in existing_rows}
    erp_owner: dict[str, str] = {}
    for row in existing_rows:
        erp = str(row.get("erpCode") or "").strip()
        if erp:
            erp_owner[erp] = _mapping_index_key(row)

    rejected = []
    seen_pin: dict[str, str] = {}
    accepted = 0
    for row in mappings:
        uid = str(row.get("deviceUserId") or "").strip()
        if not uid:
            continue
        kind = str(row.get("kind") or row.get("role") or "Staff").strip() or "Staff"
        erp = str(row.get("erpCode") or row.get("employeeId") or row.get("admissionNumber") or "").strip()
        sn = str(row.get("deviceSerial") or "").strip().upper()
        item = {
            "deviceUserId": uid,
            "deviceSerial": sn,
            "name": str(row.get("name") or "").strip(),
            "kind": kind,
            "erpCode": erp,
            "department": str(row.get("department") or row.get("class") or "").strip(),
        }
        pin_scope = f"{sn}::{uid}" if sn else uid
        if pin_scope in seen_pin and seen_pin[pin_scope] != erp:
            rejected.append({**item, "reason": "duplicate_conflicting_mapping"})
            continue
        seen_pin[pin_scope] = erp
        current = by_key.get(pin_scope) or by_key.get(uid)
        current_erp = str((current or {}).get("erpCode") or "").strip()
        if current_erp and erp and current_erp != erp:
            rejected.append({**item, "reason": "verified_identity_conflict", "existingErpCode": current_erp})
            continue
        if current_erp and not erp:
            rejected.append({**item, "reason": "verified_identity_protected", "existingErpCode": current_erp})
            continue
        if erp and erp in erp_owner and erp_owner[erp] not in {pin_scope, uid}:
            rejected.append({**item, "reason": "erp_already_mapped", "existingPin": erp_owner[erp]})
            continue
        if erp and require_existing_erp:
            check = validate_erp_code(db, campus_id, kind, erp)
            if not check.get("ok"):
                rejected.append({**item, "reason": check.get("reason") or "erp_not_found"})
                continue
            item["name"] = str(check.get("name") or item["name"])
            item["kind"] = str(check.get("kind") or kind)
        elif not erp:
            if _is_legacy_seed_identity(uid, item["name"]):
                item["name"] = ""
                item["department"] = ""
        by_key[pin_scope] = item
        if pin_scope != uid and uid in by_key and not str(by_key[uid].get("deviceSerial") or "").strip():
            by_key.pop(uid, None)
        if erp:
            erp_owner[erp] = pin_scope
        accepted += 1
    cleaned = list(by_key.values())
    _persist_mappings(db, campus_id, cleaned)
    return {"saved": len(cleaned), "accepted": accepted, "mappings": cleaned, "rejected": rejected}


def _day_public_id(device_user_id: str, day: str, erp_code: str = "") -> str:
    code = (erp_code or "").strip()
    if code:
        return f"BIO-{code}-{day}"
    return f"BIO-DEV-{device_user_id}-{day}"


def _get_ops(db: Session, campus_id: UUID, collection: str, public_id: str) -> OpsRecord | None:
    return db.scalar(
        select(OpsRecord).where(
            OpsRecord.campus_id == campus_id,
            OpsRecord.collection == collection,
            OpsRecord.public_id == public_id,
        )
    )


def _upsert_ops(db: Session, campus_id: UUID, collection: str, public_id: str, body: dict) -> OpsRecord:
    found = _get_ops(db, campus_id, collection, public_id)
    if found is None:
        found = OpsRecord(campus_id=campus_id, collection=collection, public_id=public_id, body=body)
        db.add(found)
    else:
        found.body = body
        found.updated_at = utcnow()
        flag_modified(found, "body")
    db.flush()
    return found


def _delete_ops(db: Session, campus_id: UUID, collection: str, public_id: str) -> None:
    found = _get_ops(db, campus_id, collection, public_id)
    if found is not None:
        db.delete(found)
        db.flush()


def _ops_bodies(db: Session, campus_id: UUID, collection: str) -> list[dict]:
    rows = []
    for rec in db.scalars(
        select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == collection)
    ).all():
        body = dict(rec.body or {})
        body["_publicId"] = rec.public_id
        rows.append(body)
    return rows


def _apply_punch_to_day(body: dict, clock: str, direction: str, punched_at: datetime) -> dict:
    cutoff = _fn_cutoff()
    is_morning = punched_at.time() < cutoff
    half = "morning" if is_morning else "afternoon"
    cin_key = f"{half}CheckIn"
    cout_key = f"{half}CheckOut"
    status_key = f"{half}Status"

    if direction == "Out":
        body[cout_key] = clock
        body[status_key] = "Checked Out"
        if not body.get(cin_key):
            # Out without prior In still records presence for the half.
            body[cin_key] = body.get(cin_key) or clock
            if body.get(status_key) != "Checked Out":
                body[status_key] = "Checked In"
    elif direction == "In":
        if not body.get(cin_key):
            body[cin_key] = clock
        body[status_key] = "Checked In" if not body.get(cout_key) else "Checked Out"
    else:
        # Unknown direction: first punch = in, later = out for that half.
        if not body.get(cin_key):
            body[cin_key] = clock
            body[status_key] = "Checked In"
        else:
            body[cout_key] = clock
            body[status_key] = "Checked Out"

    morning_ok = bool(body.get("morningCheckIn") or body.get("morningCheckOut"))
    afternoon_ok = bool(body.get("afternoonCheckIn") or body.get("afternoonCheckOut"))
    if morning_ok and afternoon_ok:
        day_status = "Present"
    elif morning_ok or afternoon_ok:
        day_status = "Half Day"
    else:
        day_status = "Absent"
    body["dayStatus"] = day_status
    body["biometricStatus"] = day_status
    body["punchTime"] = body.get("morningCheckIn") or body.get("afternoonCheckIn") or clock
    body["lastSync"] = utcnow().isoformat()
    return body


def _record_ingest_error(db: Session, campus_id: UUID, payload: dict) -> None:
    err_id = f"ERR-{utcnow().strftime('%Y%m%d%H%M%S')}-{payload.get('reason', 'error')}"[:80]
    body = {**payload, "id": err_id, "ingestedAt": utcnow().isoformat()}
    _upsert_ops(db, campus_id, ERROR_COLLECTION, err_id, body)


def ingest_parsed_punches(
    db: Session,
    *,
    campus_id: UUID,
    serial: str,
    punches: list[dict],
    source: str = "ESSL ADMS",
    raw_payload: str = "",
) -> dict:
    mappings = load_mappings(db, campus_id)
    device = device_by_serial(serial) or {"name": serial, "serial": serial, "location": ""}
    stored_raw = 0
    duplicates = 0
    updated_days = 0
    unmapped = 0
    ingested_at = utcnow().isoformat()

    for punch in punches:
        uid = punch["deviceUserId"]
        day = punch["date"]
        when: datetime = punch["punchedAt"]
        raw_id = f"RAW-{serial}-{uid}-{when.strftime('%Y%m%d%H%M%S')}"
        mapping = resolve_mapping(mappings, serial=serial, pin=uid)
        erp = str(mapping.get("erpCode") or "").strip()
        kind = str(mapping.get("kind") or "Staff").strip() or "Staff"
        name = str(mapping.get("name") or "").strip() or f"Device user {uid}"
        mapping_status = "mapped" if erp else "pending"
        if not erp:
            unmapped += 1

        raw_body = {
            "id": raw_id,
            "deviceSerial": serial,
            "deviceName": device.get("name"),
            "deviceUserId": uid,
            "biometricPin": uid,
            "name": name,
            "erpCode": erp,
            "kind": kind,
            "mappingStatus": mapping_status,
            "date": day,
            "clock": punch["clock"],
            "direction": punch.get("direction") or "",
            "statusCode": punch.get("statusCode") or "",
            "verifyType": punch.get("verifyType") or "",
            "verificationMethod": punch.get("verifyType") or "",
            "source": source,
            "punchedAt": when.isoformat(sep=" "),
            "rawLine": punch.get("rawLine") or "",
            "rawPayload": (raw_payload or "")[:2000],
            "ingestedAt": ingested_at,
            "finalized": False,
        }
        if _get_ops(db, campus_id, RAW_COLLECTION, raw_id) is not None:
            duplicates += 1
            continue

        _upsert_ops(db, campus_id, RAW_COLLECTION, raw_id, raw_body)
        stored_raw += 1

        day_id = _day_public_id(uid, day, erp)
        existing = _get_ops(db, campus_id, PUNCH_COLLECTION, day_id)
        body = dict(existing.body) if existing and existing.body else {
            "id": day_id,
            "date": day,
            "source": source,
            "deviceUserId": uid,
            "deviceSerial": serial,
            "person": name,
            "role": kind,
            "morningCheckIn": "",
            "morningCheckOut": "",
            "afternoonCheckIn": "",
            "afternoonCheckOut": "",
            "morningStatus": "Absent",
            "afternoonStatus": "Absent",
            "finalized": False,
        }
        # Never overwrite a manually finalized / overridden row.
        if existing and existing.body and (
            existing.body.get("finalized") is True
            or str(existing.body.get("changedBy") or "").strip()
        ):
            continue

        body["person"] = name
        body["role"] = kind
        body["deviceUserId"] = uid
        body["biometricPin"] = uid
        body["deviceSerial"] = serial
        body["source"] = source
        body["mapped"] = bool(erp)
        body["mappingStatus"] = mapping_status
        body["finalized"] = False
        if erp:
            if kind.lower() in {"student", "pupil"}:
                body["admissionNumber"] = erp
                body["admissionNo"] = erp
                body.pop("employeeId", None)
            else:
                body["employeeId"] = erp
                body["employeeCode"] = erp
            body["finalStatus"] = body.get("finalStatus") or ""
        else:
            body["finalStatus"] = "Pending mapping"
            body.pop("employeeId", None)
            body.pop("admissionNumber", None)
        body = _apply_punch_to_day(body, punch["clock"], punch.get("direction") or "", when)
        # Provisional biometric status only — attendance sync / mentor override finalizes.
        if not erp:
            body["finalStatus"] = "Pending mapping"
        elif not body.get("finalStatus") or body.get("finalStatus") == "Pending mapping":
            body["finalStatus"] = body.get("biometricStatus") or body.get("dayStatus")
        body["finalized"] = False
        _upsert_ops(db, campus_id, PUNCH_COLLECTION, day_id, body)
        updated_days += 1

    db.commit()
    return {
        "accepted": len(punches),
        "rawStored": stored_raw,
        "duplicates": duplicates,
        "daysUpdated": updated_days,
        "unmapped": unmapped,
        "deviceSerial": serial,
    }


def ingest_attlog(db: Session, *, sn: str, body: str | bytes, stamp: str = "") -> dict:
    if not adms_enabled():
        return {"accepted": 0, "disabled": True, "okText": "OK: 0"}
    serial = str(sn or "").strip()
    raw_text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else (body or "")
    if not serial:
        return {"accepted": 0, "error": "missing_sn", "okText": "OK: 0"}
    if serial.upper() in EXCLUDED_SERIALS or serial.upper().startswith("C3-"):
        log.warning("eSSL punch from excluded access panel SN %s ignored", serial)
        return {"accepted": 0, "error": "excluded_device", "okText": "OK: 0"}
    if serial.upper() not in allowed_serials():
        log.warning("eSSL punch from unknown SN %s rejected", serial)
        try:
            campus_id = resolve_campus_id(db)
            _record_ingest_error(
                db,
                campus_id,
                {"reason": "unknown_sn", "deviceSerial": serial, "preview": raw_text[:120]},
            )
            db.commit()
        except Exception:
            db.rollback()
        return {"accepted": 0, "error": "unknown_sn", "okText": "OK: 0"}
    punches, invalid = parse_attlog_body(raw_text)
    campus_id = resolve_campus_id(db)
    for item in invalid:
        _record_ingest_error(db, campus_id, {**item, "deviceSerial": serial, "stamp": stamp})
    if not punches:
        db.commit()
        return {"accepted": 0, "invalidLines": len(invalid), "okText": "OK: 0", "stamp": stamp}
    result = ingest_parsed_punches(
        db,
        campus_id=campus_id,
        serial=serial,
        punches=punches,
        raw_payload=raw_text,
    )
    # Device expects OK: <count of records in this POST>, including duplicates acknowledged.
    result["okText"] = f"OK: {result['accepted']}"
    result["stamp"] = stamp
    result["invalidLines"] = len(invalid)
    return result


def option_response(sn: str) -> str:
    serial = str(sn or "").strip() or "UNKNOWN"
    # Minimal ADMS options so the device keeps pushing ATTLOG in realtime.
    lines = [
        f"GET OPTION FROM: {serial}",
        "ATTLOGStamp=9999",
        "OPERLOGStamp=9999",
        "ATTPHOTOStamp=9999",
        "ErrorDelay=60",
        "Delay=30",
        "TransTimes=00:00;23:59",
        "TransInterval=1",
        "TransFlag=TransData AttLog\tOpLog\tAttPhoto",
        "TimeZone=330",
        "Realtime=1",
        "Encrypt=0",
    ]
    return "\n".join(lines)


def import_csv_text(db: Session, campus_id: UUID, text: str, *, default_serial: str = "") -> dict:
    """Import eTimeTrackLite-style CSV/TSV: UserID, Name, DateTime, In/Out, Device SN."""
    sample = text.lstrip()[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel
        if "\t" in sample.splitlines()[0] if sample else "":
            dialect = csv.excel_tab
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    punches: list[dict] = []
    serial_fallback = default_serial or next((d["serial"] for d in KNOWN_DEVICES if d.get("pilot")), KNOWN_DEVICES[0]["serial"])
    for row in reader:
        lowered = {str(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        pin = lowered.get("user id") or lowered.get("userid") or lowered.get("pin") or lowered.get("enrollnumber") or ""
        stamp = (
            lowered.get("date and time")
            or lowered.get("datetime")
            or lowered.get("date time")
            or lowered.get("punch time")
            or ""
        )
        if not pin or not stamp:
            # Try positional-ish combined date + time columns
            d = lowered.get("date") or ""
            t = lowered.get("time") or ""
            stamp = f"{d} {t}".strip()
        if not pin or not stamp:
            continue
        direction_raw = (lowered.get("in or out") or lowered.get("inout") or lowered.get("status") or "").lower()
        if "out" in direction_raw:
            status = "1"
        elif "in" in direction_raw:
            status = "0"
        else:
            status = ""
        sn = lowered.get("device serial number") or lowered.get("device sn") or lowered.get("serial") or serial_fallback
        line = f"{pin}\t{stamp}\t{status}\t1\t0\t0\t0"
        parsed = parse_attlog_line(line)
        if not parsed:
            continue
        parsed["rawLine"] = line
        punches.append({**parsed, "_serial": sn})

    by_sn: dict[str, list[dict]] = {}
    for p in punches:
        sn = p.pop("_serial", serial_fallback)
        by_sn.setdefault(sn, []).append(p)

    totals = {"accepted": 0, "rawStored": 0, "daysUpdated": 0, "unmapped": 0, "devices": []}
    for sn, group in by_sn.items():
        result = ingest_parsed_punches(db, campus_id=campus_id, serial=sn, punches=group, source="ESSL CSV")
        totals["accepted"] += result["accepted"]
        totals["rawStored"] += result["rawStored"]
        totals["daysUpdated"] += result["daysUpdated"]
        totals["unmapped"] += result["unmapped"]
        totals["devices"].append(sn)
    return totals


# ---------------------------------------------------------------------------
# On-site eTimeTrackLite sync agent (tools/essl-sync-agent)
# ---------------------------------------------------------------------------

AGENT_COLLECTION = "essl-agents"
DIRECTORY_COLLECTION = "essl-directory"
AGENT_SOURCE = "ESSL eTTL SYNC"
AGENT_MAX_BATCH = 1000


def agent_enabled() -> bool:
    return bool(str(settings.essl_agent_token or "").strip())


def _clean_agent_id(agent_id: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]", "-", str(agent_id or "").strip())[:60]
    return text or "agent"


def _direction_status(direction: str) -> str:
    text = str(direction or "").strip().lower()
    if text in {"in", "i", "0", "checkin", "check-in"}:
        return "0"
    if text in {"out", "o", "1", "checkout", "check-out"}:
        return "1"
    return ""


def record_agent_heartbeat(db: Session, campus_id: UUID, agent_id: str, info: dict | None = None, batch: dict | None = None) -> dict:
    aid = _clean_agent_id(agent_id)
    existing = _get_ops(db, campus_id, AGENT_COLLECTION, aid)
    body = dict(existing.body) if existing and existing.body else {"id": aid, "totals": {"accepted": 0, "rawStored": 0, "duplicates": 0, "rejected": 0}}
    now = utcnow().isoformat()
    body["lastSeenAt"] = now
    if info:
        body["info"] = {k: str(v)[:200] for k, v in info.items() if k in {"version", "host", "python", "database", "since"}}
    if batch is not None:
        totals = dict(body.get("totals") or {})
        for key in ("accepted", "rawStored", "duplicates", "rejected"):
            totals[key] = int(totals.get(key) or 0) + int(batch.get(key) or 0)
        body["totals"] = totals
        body["lastBatchAt"] = now
        body["lastBatch"] = {k: batch.get(k) for k in ("accepted", "rawStored", "duplicates", "rejected", "unmapped")}
        if batch.get("latestPunchAt"):
            prev = str(body.get("latestPunchAt") or "")
            body["latestPunchAt"] = max(prev, str(batch["latestPunchAt"]))
    _upsert_ops(db, campus_id, AGENT_COLLECTION, aid, body)
    db.commit()
    return body


def ingest_agent_punches(db: Session, campus_id: UUID, punches: list[dict]) -> dict:
    """Punches read from the eTimeTrackLite database by the on-site agent.

    Each item: {serial, userId, logDate: 'YYYY-MM-DD HH:MM:SS' (campus local), direction?, verifyType?}.
    Idempotent: the raw id is SN + PIN + timestamp, so a resent punch counts as a duplicate.
    """
    allowed = allowed_serials()
    rejected: list[dict] = []
    by_sn: dict[str, list[dict]] = {}
    latest = ""
    for idx, item in enumerate(punches):
        if not isinstance(item, dict):
            rejected.append({"index": idx, "reason": "not_an_object"})
            continue
        serial = str(item.get("serial") or "").strip().upper()
        pin = str(item.get("userId") or "").strip()
        stamp = str(item.get("logDate") or "").strip()
        if not serial or not pin or not stamp:
            rejected.append({"index": idx, "reason": "missing_field"})
            continue
        if serial in EXCLUDED_SERIALS or serial.startswith("C3-") or serial not in allowed:
            rejected.append({"index": idx, "reason": "serial_not_allowed", "serial": serial})
            continue
        status = _direction_status(item.get("direction") or "")
        verify = re.sub(r"[^0-9]", "", str(item.get("verifyType") or ""))[:3] or "1"
        line = f"{pin}\t{stamp[:19]}\t{status}\t{verify}\t0\t0"
        try:
            when = datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            rejected.append({"index": idx, "reason": "invalid_datetime", "preview": stamp[:30]})
            continue
        parsed = {
            "deviceUserId": pin,
            "punchedAt": when,
            "date": when.date().isoformat(),
            "clock": when.strftime("%H:%M"),
            "statusCode": status,
            "direction": "In" if status in _STATUS_IN else "Out" if status in _STATUS_OUT else "",
            "verifyType": verify,
            "rawLine": line,
        }
        by_sn.setdefault(serial, []).append(parsed)
        punched = parsed["punchedAt"].isoformat(sep=" ")
        latest = max(latest, punched)

    totals = {"accepted": 0, "rawStored": 0, "duplicates": 0, "daysUpdated": 0, "unmapped": 0}
    for serial, group in by_sn.items():
        result = ingest_parsed_punches(db, campus_id=campus_id, serial=serial, punches=group, source=AGENT_SOURCE)
        for key in totals:
            totals[key] += int(result.get(key) or 0)
    return {**totals, "rejected": len(rejected), "rejectedItems": rejected[:50], "latestPunchAt": latest}


def save_agent_directory(db: Session, campus_id: UUID, agent_id: str, users: list[dict]) -> dict:
    """eTimeTrackLite employee list (device User ID → name / department) to help build mappings.

    Stored as reference only — it never sets ERP codes.
    """
    cleaned = []
    seen = set()
    for row in users:
        if not isinstance(row, dict):
            continue
        uid = str(row.get("userId") or "").strip()[:40]
        if not uid or uid in seen:
            continue
        seen.add(uid)
        cleaned.append(
            {
                "deviceUserId": uid,
                "name": str(row.get("name") or "").strip()[:120],
                "department": str(row.get("department") or "").strip()[:120],
                "designation": str(row.get("designation") or "").strip()[:120],
                "cardNumber": str(row.get("cardNumber") or "").strip()[:40],
            }
        )
    body = {"id": "DIRECTORY", "agentId": _clean_agent_id(agent_id), "users": cleaned, "updatedAt": utcnow().isoformat()}
    _upsert_ops(db, campus_id, DIRECTORY_COLLECTION, "DIRECTORY", body)
    db.commit()
    return {"saved": len(cleaned)}


def agent_summaries(db: Session, campus_id: UUID) -> list[dict]:
    rows = db.scalars(
        select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == AGENT_COLLECTION)
    ).all()
    out = []
    for rec in rows:
        body = dict(rec.body or {})
        out.append(
            {
                "agentId": body.get("id"),
                "lastSeenAt": body.get("lastSeenAt"),
                "lastBatchAt": body.get("lastBatchAt"),
                "latestPunchAt": body.get("latestPunchAt"),
                "totals": body.get("totals") or {},
                "info": body.get("info") or {},
            }
        )
    return out


def _directory_index(db: Session, campus_id: UUID) -> dict[str, dict]:
    rec = _get_ops(db, campus_id, DIRECTORY_COLLECTION, "DIRECTORY")
    users = (rec.body or {}).get("users") if rec and rec.body else []
    out = {}
    for row in users or []:
        uid = str(row.get("deviceUserId") or "").strip()
        if uid:
            out[uid] = dict(row)
    return out


def _enrich_mapping(db: Session, campus_id: UUID, row: dict, directory: dict[str, dict] | None = None) -> dict:
    item = dict(row)
    uid = str(item.get("deviceUserId") or "").strip()
    erp = str(item.get("erpCode") or "").strip()
    kind = str(item.get("kind") or "Staff").strip() or "Staff"
    school = (directory or {}).get(uid) or {}
    school_name = str(school.get("name") or "").strip()
    item["schoolName"] = school_name
    item["erpName"] = ""
    item["employeeCode"] = ""
    item["admissionNumber"] = ""
    if not erp:
        item["verificationStatus"] = "unresolved"
        item["name"] = school_name or ""
        return item
    check = validate_erp_code(db, campus_id, kind, erp)
    if check.get("ok"):
        item["verificationStatus"] = "verified"
        item["erpName"] = str(check.get("name") or "")
        item["name"] = item["erpName"] or item.get("name") or ""
        item["kind"] = str(check.get("kind") or kind)
        if str(item["kind"]).lower() in {"student", "pupil"}:
            item["admissionNumber"] = erp
        else:
            item["employeeCode"] = erp
        return item
    item["verificationStatus"] = "erp_missing"
    item["name"] = school_name or ""
    return item


def _paginate(items: list, page: int, page_size: int) -> dict:
    page = max(1, int(page or 1))
    page_size = min(100, max(1, int(page_size or 25)))
    total = len(items)
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": total,
        "page": page,
        "pageSize": page_size,
        "pages": max(1, (total + page_size - 1) // page_size) if total else 1,
    }


def _matches_query(row: dict, query: str, fields: tuple[str, ...]) -> bool:
    needle = str(query or "").strip().lower()
    if not needle:
        return True
    return any(needle in str(row.get(field) or "").lower() for field in fields)


def list_enriched_mappings(
    db: Session,
    *,
    q: str = "",
    status: str = "",
    kind: str = "",
    page: int | None = None,
    page_size: int = 25,
) -> dict | list[dict]:
    campus_id = resolve_campus_id(db)
    directory = _directory_index(db, campus_id)
    rows = [_enrich_mapping(db, campus_id, row, directory) for row in _saved_mapping_rows(db, campus_id)]
    status_l = str(status or "").strip().lower()
    kind_l = str(kind or "").strip().lower()
    filtered = []
    for row in rows:
        if status_l and str(row.get("verificationStatus") or "").lower() != status_l:
            continue
        if kind_l and kind_l not in str(row.get("kind") or "").lower():
            continue
        if not _matches_query(
            row,
            q,
            ("deviceUserId", "erpCode", "employeeCode", "admissionNumber", "name", "erpName", "schoolName", "deviceSerial"),
        ):
            continue
        filtered.append(row)
    filtered.sort(key=lambda r: (str(r.get("deviceUserId") or ""), str(r.get("deviceSerial") or "")))
    if page is None:
        return filtered
    return _paginate(filtered, page, page_size)


def _raw_is_mapped(body: dict, mappings: dict[str, dict]) -> tuple[bool, dict]:
    pin = str(body.get("biometricPin") or body.get("deviceUserId") or "").strip()
    serial = str(body.get("deviceSerial") or "").strip()
    mapping = resolve_mapping(mappings, serial=serial, pin=pin)
    erp = str(mapping.get("erpCode") or "").strip()
    return bool(erp), mapping


def list_raw_punches(
    db: Session,
    *,
    q: str = "",
    mapping_status: str = "",
    date: str = "",
    serial: str = "",
    page: int = 1,
    page_size: int = 25,
) -> dict:
    campus_id = resolve_campus_id(db)
    mappings = load_mappings(db, campus_id)
    directory = _directory_index(db, campus_id)
    status_l = str(mapping_status or "").strip().lower()
    date_l = str(date or "").strip()[:10]
    serial_l = str(serial or "").strip().upper()
    rows = []
    for body in _ops_bodies(db, campus_id, RAW_COLLECTION):
        mapped, mapping = _raw_is_mapped(body, mappings)
        pin = str(body.get("biometricPin") or body.get("deviceUserId") or "").strip()
        erp = str(mapping.get("erpCode") or "").strip() if mapped else ""
        kind = str(mapping.get("kind") or body.get("kind") or "").strip()
        erp_name = ""
        if mapped:
            check = validate_erp_code(db, campus_id, kind or "Staff", erp)
            erp_name = str(check.get("name") or mapping.get("name") or "")
        school_name = str((directory.get(pin) or {}).get("name") or "").strip()
        item = {
            "id": body.get("id") or body.get("_publicId"),
            "deviceUserId": pin,
            "biometricPin": pin,
            "deviceSerial": body.get("deviceSerial") or "",
            "erpCode": erp,
            "employeeName": erp_name if mapped else "Unresolved",
            "schoolName": school_name,
            "kind": kind if mapped else "",
            "punchedAt": body.get("punchedAt") or "",
            "date": body.get("date") or "",
            "clock": body.get("clock") or "",
            "direction": effective_direction(body),
            "mappingStatus": "mapped" if mapped else "pending",
            "source": body.get("source") or "",
        }
        if status_l and item["mappingStatus"] != status_l:
            continue
        if date_l and str(item.get("date") or "")[:10] != date_l:
            continue
        if serial_l and str(item.get("deviceSerial") or "").upper() != serial_l:
            continue
        if not _matches_query(
            item,
            q,
            ("deviceUserId", "deviceSerial", "erpCode", "employeeName", "schoolName", "punchedAt", "direction"),
        ):
            continue
        rows.append(item)
    rows.sort(key=lambda r: str(r.get("punchedAt") or ""), reverse=True)
    page_data = _paginate(rows, page, page_size)
    page_data["rawPunchCount"] = len(rows)
    return page_data


def _rollup_day_from_punches(punches: list[dict]) -> dict:
    """Apply the existing FN/AN biometric rules to one PIN/day punch list."""
    body = {
        "morningCheckIn": "",
        "morningCheckOut": "",
        "afternoonCheckIn": "",
        "afternoonCheckOut": "",
        "morningStatus": "Absent",
        "afternoonStatus": "Absent",
    }
    ordered = sorted(punches, key=lambda r: str(r.get("punchedAt") or ""))
    for punch in ordered:
        when_text = str(punch.get("punchedAt") or "")
        try:
            when = datetime.fromisoformat(when_text.replace(" ", "T")[:19])
        except ValueError:
            continue
        body = _apply_punch_to_day(
            body,
            str(punch.get("clock") or when.strftime("%H:%M")),
            str(punch.get("direction") or ""),
            when,
        )
    first = ordered[0] if ordered else {}
    last = ordered[-1] if ordered else {}
    return {
        "firstPunchAt": first.get("punchedAt") or "",
        "lastPunchAt": last.get("punchedAt") or "",
        "punchCount": len(ordered),
        "morningCheckIn": body.get("morningCheckIn") or "",
        "morningCheckOut": body.get("morningCheckOut") or "",
        "afternoonCheckIn": body.get("afternoonCheckIn") or "",
        "afternoonCheckOut": body.get("afternoonCheckOut") or "",
        "biometricStatus": body.get("biometricStatus") or body.get("dayStatus") or "",
        "punches": [
            {
                "id": punch.get("id") or "",
                "punchedAt": punch.get("punchedAt") or "",
                "clock": punch.get("clock") or "",
                "direction": punch.get("direction") or "",
                "deviceSerial": punch.get("deviceSerial") or "",
                "mappingStatus": punch.get("mappingStatus") or "",
            }
            for punch in ordered
        ],
    }


def list_day_status(
    db: Session,
    *,
    q: str = "",
    mapping_status: str = "",
    date: str = "",
    page: int = 1,
    page_size: int = 25,
) -> dict:
    """Day rows derived from stored raw punches. Does not convert attendance."""
    campus_id = resolve_campus_id(db)
    listed = list_raw_punches(
        db,
        q=q,
        mapping_status=mapping_status,
        date=date,
        page=1,
        page_size=100,
    )
    # list_raw_punches paginates at 100; collect every matching raw punch.
    punches = list(listed.get("items") or [])
    total_raw = int(listed.get("total") or 0)
    page_no = 2
    while len(punches) < total_raw:
        more = list_raw_punches(
            db,
            q=q,
            mapping_status=mapping_status,
            date=date,
            page=page_no,
            page_size=100,
        )
        batch = list(more.get("items") or [])
        if not batch:
            break
        punches.extend(batch)
        page_no += 1

    groups: dict[tuple[str, str], list[dict]] = {}
    for punch in punches:
        key = (str(punch.get("date") or "")[:10], str(punch.get("deviceUserId") or ""))
        groups.setdefault(key, []).append(punch)

    rows = []
    for (day, pin), group in groups.items():
        summary = _rollup_day_from_punches(group)
        sample = group[0]
        mapped = sample.get("mappingStatus") == "mapped"
        erp = str(sample.get("erpCode") or "")
        day_id = _day_public_id(pin, day, erp if mapped else "")
        existing = _get_ops(db, campus_id, PUNCH_COLLECTION, day_id)
        stored = dict(existing.body) if existing and existing.body else {}
        locked = _day_is_locked(stored)
        rows.append(
            {
                "id": stored.get("id") or day_id,
                "date": day,
                "deviceUserId": pin,
                "erpCode": erp,
                "employeeName": sample.get("employeeName") or "Unresolved",
                "schoolName": sample.get("schoolName") or "",
                "person": (sample.get("employeeName") if mapped else "") or sample.get("schoolName") or f"Device user {pin}",
                "kind": sample.get("kind") or "",
                "role": sample.get("kind") or "",
                "mappingStatus": "mapped" if mapped else "pending",
                "firstPunchAt": summary["firstPunchAt"],
                "lastPunchAt": summary["lastPunchAt"],
                "punchCount": summary["punchCount"],
                "morningCheckIn": summary["morningCheckIn"],
                "morningCheckOut": summary["morningCheckOut"],
                "afternoonCheckIn": summary["afternoonCheckIn"],
                "afternoonCheckOut": summary["afternoonCheckOut"],
                "biometricStatus": summary["biometricStatus"],
                "finalStatus": stored.get("finalStatus") if locked else (summary["biometricStatus"] or stored.get("finalStatus") or ""),
                "changedBy": stored.get("changedBy") or "",
                "reason": stored.get("reason") or "",
                "punches": summary["punches"],
            }
        )
    rows.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("lastPunchAt") or "")), reverse=True)
    page_data = _paginate(rows, page, page_size)
    page_data["dayCount"] = len(rows)
    page_data["rawPunchCount"] = total_raw
    return page_data


def list_unmapped_pins(
    db: Session,
    *,
    q: str = "",
    serial: str = "",
    page: int = 1,
    page_size: int = 25,
) -> dict:
    campus_id = resolve_campus_id(db)
    mappings = load_mappings(db, campus_id)
    directory = _directory_index(db, campus_id)
    groups: dict[str, dict] = {}
    pending_raw = 0
    serial_l = str(serial or "").strip().upper()
    for body in _ops_bodies(db, campus_id, RAW_COLLECTION):
        mapped, _mapping = _raw_is_mapped(body, mappings)
        if mapped:
            continue
        pending_raw += 1
        pin = str(body.get("biometricPin") or body.get("deviceUserId") or "").strip()
        if not pin:
            continue
        sn = str(body.get("deviceSerial") or "").strip().upper()
        if serial_l and sn != serial_l:
            continue
        group = groups.setdefault(
            pin,
            {
                "deviceUserId": pin,
                "biometricPin": pin,
                "punchCount": 0,
                "deviceSerials": [],
                "latestPunchAt": "",
                "schoolName": str((directory.get(pin) or {}).get("name") or "").strip(),
                "mappingStatus": "pending",
                "employeeName": "Unresolved",
            },
        )
        group["punchCount"] += 1
        if sn and sn not in group["deviceSerials"]:
            group["deviceSerials"].append(sn)
        stamp = str(body.get("punchedAt") or "")
        if stamp > str(group.get("latestPunchAt") or ""):
            group["latestPunchAt"] = stamp
    rows = []
    for group in groups.values():
        group["deviceSerials"] = sorted(group["deviceSerials"])
        if not _matches_query(group, q, ("deviceUserId", "schoolName", "latestPunchAt")) and q:
            serials = " ".join(group.get("deviceSerials") or [])
            if str(q).strip().lower() not in serials.lower():
                continue
        rows.append(group)
    rows.sort(key=lambda r: str(r.get("latestPunchAt") or ""), reverse=True)
    page_data = _paginate(rows, page, page_size)
    page_data["pendingUniquePinCount"] = len(groups)
    page_data["pendingRawPunchCount"] = pending_raw
    return page_data


def list_mapping_candidates(
    db: Session,
    *,
    kind: str = "Staff",
    q: str = "",
    page: int = 1,
    page_size: int = 25,
) -> dict:
    campus_id = resolve_campus_id(db)
    kind_l = str(kind or "Staff").strip().lower()
    rows = []
    if kind_l in {"student", "pupil"}:
        for student in db.scalars(select(Student).where(Student.campus_id == campus_id)).all():
            item = {
                "kind": "Student",
                "erpCode": str(student.admission_number or "").strip(),
                "name": str(student.full_name or "").strip(),
                "detail": " ".join(p for p in [student.class_name, student.section] if p),
            }
            if item["erpCode"] and _matches_query(item, q, ("erpCode", "name", "detail")):
                rows.append(item)
    else:
        for emp in db.scalars(select(HrEmployee).where(HrEmployee.campus_id == campus_id)).all():
            item = {
                "kind": "Staff",
                "erpCode": str(emp.employee_code or "").strip(),
                "name": f"{emp.first_name} {emp.last_name}".strip(),
                "detail": str(emp.department or emp.designation or "").strip(),
            }
            if item["erpCode"] and _matches_query(item, q, ("erpCode", "name", "detail")):
                rows.append(item)
    rows.sort(key=lambda r: (r["name"].lower(), r["erpCode"]))
    return _paginate(rows, page, page_size)


def mapping_report(db: Session) -> dict:
    campus_id = resolve_campus_id(db)
    unique_rows = _saved_mapping_rows(db, campus_id)
    with_code = [r for r in unique_rows if str(r.get("erpCode") or "").strip()]
    without = [r for r in unique_rows if not str(r.get("erpCode") or "").strip()]
    unmapped = list_unmapped_pins(db, page=1, page_size=100)
    return {
        "mappingsTotal": len(unique_rows),
        "mappingsWithErpCode": len(with_code),
        "mappingsMissingErpCode": len(without),
        "pendingPunchPins": unmapped["items"],
        "pendingPunchCount": unmapped["pendingRawPunchCount"],
        "pendingRawPunchCount": unmapped["pendingRawPunchCount"],
        "pendingUniquePinCount": unmapped["pendingUniquePinCount"],
    }


def _day_is_locked(body: dict | None) -> bool:
    if not body:
        return False
    return body.get("finalized") is True or bool(str(body.get("changedBy") or "").strip())


def reconcile_stored_punches(
    db: Session,
    campus_id: UUID,
    *,
    actor_id=None,
    pin: str = "",
) -> dict:
    """Re-apply verified mappings to stored punches. Raw punch facts stay intact."""
    mappings = load_mappings(db, campus_id)
    directory = _directory_index(db, campus_id)
    pin_filter = str(pin or "").strip()
    raw_rows = _ops_bodies(db, campus_id, RAW_COLLECTION)
    updated_raw = 0
    affected: set[tuple[str, str]] = set()
    for body in raw_rows:
        uid = str(body.get("biometricPin") or body.get("deviceUserId") or "").strip()
        if pin_filter and uid != pin_filter:
            continue
        mapped, mapping = _raw_is_mapped(body, mappings)
        if not mapped:
            continue
        erp = str(mapping.get("erpCode") or "").strip()
        kind = str(mapping.get("kind") or "Staff").strip() or "Staff"
        check = validate_erp_code(db, campus_id, kind, erp)
        name = str(check.get("name") or mapping.get("name") or "").strip()
        public_id = str(body.get("id") or body.get("_publicId") or "")
        rec = _get_ops(db, campus_id, RAW_COLLECTION, public_id)
        if rec is None or not rec.body:
            continue
        next_body = dict(rec.body)
        # Keep punch facts: serial, PIN, timestamp, direction, raw line.
        next_body["erpCode"] = erp
        next_body["kind"] = str(check.get("kind") or kind)
        next_body["name"] = name or next_body.get("name") or f"Device user {uid}"
        next_body["mappingStatus"] = "mapped"
        rec.body = next_body
        rec.updated_at = utcnow()
        flag_modified(rec, "body")
        updated_raw += 1
        affected.add((uid, str(next_body.get("date") or "")[:10]))

    rebuilt = 0
    removed_pending = 0
    skipped_locked = 0
    raw_rows = _ops_bodies(db, campus_id, RAW_COLLECTION)
    for uid, day in sorted(affected):
        if not uid or not day:
            continue
        day_punches = [
            row
            for row in raw_rows
            if str(row.get("biometricPin") or row.get("deviceUserId") or "").strip() == uid
            and str(row.get("date") or "")[:10] == day
        ]
        day_punches.sort(key=lambda r: str(r.get("punchedAt") or ""))
        if not day_punches:
            continue
        mapped, mapping = _raw_is_mapped(day_punches[0], mappings)
        if not mapped:
            continue
        erp = str(mapping.get("erpCode") or "").strip()
        kind = str(mapping.get("kind") or "Staff").strip() or "Staff"
        check = validate_erp_code(db, campus_id, kind, erp)
        name = str(check.get("name") or mapping.get("name") or "").strip()
        day_id = _day_public_id(uid, day, erp)
        existing = _get_ops(db, campus_id, PUNCH_COLLECTION, day_id)
        if existing and _day_is_locked(existing.body):
            skipped_locked += 1
            continue
        body = {
            "id": day_id,
            "date": day,
            "source": day_punches[0].get("source") or AGENT_SOURCE,
            "deviceUserId": uid,
            "biometricPin": uid,
            "deviceSerial": day_punches[0].get("deviceSerial") or "",
            "person": name or f"Device user {uid}",
            "role": str(check.get("kind") or kind),
            "morningCheckIn": "",
            "morningCheckOut": "",
            "afternoonCheckIn": "",
            "afternoonCheckOut": "",
            "morningStatus": "Absent",
            "afternoonStatus": "Absent",
            "mapped": True,
            "mappingStatus": "mapped",
            "finalized": False,
        }
        if str(body["role"]).lower() in {"student", "pupil"}:
            body["admissionNumber"] = erp
            body["admissionNo"] = erp
        else:
            body["employeeId"] = erp
            body["employeeCode"] = erp
        for punch in day_punches:
            when_text = str(punch.get("punchedAt") or "")
            try:
                when = datetime.fromisoformat(when_text.replace(" ", "T")[:19])
            except ValueError:
                continue
            body = _apply_punch_to_day(body, str(punch.get("clock") or when.strftime("%H:%M")), effective_direction(punch), when)
            body["deviceSerial"] = punch.get("deviceSerial") or body.get("deviceSerial")
        body["finalStatus"] = body.get("biometricStatus") or body.get("dayStatus")
        body["finalized"] = False
        _upsert_ops(db, campus_id, PUNCH_COLLECTION, day_id, body)
        rebuilt += 1
        pending_id = _day_public_id(uid, day, "")
        pending = _get_ops(db, campus_id, PUNCH_COLLECTION, pending_id)
        if pending and not _day_is_locked(pending.body):
            _delete_ops(db, campus_id, PUNCH_COLLECTION, pending_id)
            removed_pending += 1

    # Persist sanitized mappings so guessed seed names leave the saved list.
    cleaned = _saved_mapping_rows(db, campus_id)
    _persist_mappings(db, campus_id, cleaned)
    db.flush()
    _ = actor_id
    _ = directory
    return {
        "updatedRaw": updated_raw,
        "rebuiltDays": rebuilt,
        "removedPendingDays": removed_pending,
        "skippedLockedDays": skipped_locked,
        "mappingsKept": len(cleaned),
        "pendingUniquePinCount": list_unmapped_pins(db, page=1, page_size=1)["pendingUniquePinCount"],
        "pendingRawPunchCount": list_unmapped_pins(db, page=1, page_size=1)["pendingRawPunchCount"],
    }


def status_snapshot(db: Session) -> dict:
    campus_id = resolve_campus_id(db)
    raw_count = len(
        db.scalars(
            select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == RAW_COLLECTION)
        ).all()
    )
    day_count = len(
        db.scalars(
            select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == PUNCH_COLLECTION)
        ).all()
    )
    report = mapping_report(db)
    agents = agent_summaries(db, campus_id)
    agent_stored = sum(int((a.get("totals") or {}).get("rawStored") or 0) for a in agents)
    return {
        "enabled": adms_enabled(),
        "campusId": str(campus_id),
        "database": "sqlite" if settings.is_sqlite else "postgresql",
        "timezone": settings.campus_timezone,
        "liveDeviceConnectivity": "agent" if agent_stored else "pending",
        # Stored ADMS rows may be from simulate_essl_device.py — not proof of a physical device.
        # Agent rows come from the school's eTimeTrackLite database, i.e. real device punches.
        "punchesStored": raw_count > 0,
        "realDevicePunchConfirmed": agent_stored > 0,
        "agentEnabled": agent_enabled(),
        "agents": agents,
        "devicesKnown": len(KNOWN_DEVICES),
        "allowedSerials": sorted(allowed_serials()),
        "excludedDevices": sorted(EXCLUDED_SERIALS),
        "rawPunches": raw_count,
        "dayRows": day_count,
        "mappings": report["mappingsTotal"],
        "mappingsWithErpCode": report["mappingsWithErpCode"],
        "mappingsMissingErpCode": report["mappingsMissingErpCode"],
        "pendingPunchCount": report["pendingPunchCount"],
        "fnCutoff": str(settings.essl_fn_cutoff or "12:00"),
        "pushPaths": ["/iclock/cdata", "/iclock/getrequest"],
        "pilotSerial": next((d["serial"] for d in KNOWN_DEVICES if d.get("pilot")), None),
        "existingEsslServer": "192.168.1.235:99",
        "note": "Live path: tools/essl-sync-agent reads eTimeTrackLite (devices stay pointed at it). Do not re-point machines.",
    }


def _campus_today_iso() -> str:
    """Campus-local calendar day as YYYY-MM-DD (same clock attendance_sync uses)."""
    from app.services.substitute_duties import local_now

    return local_now().date().isoformat()


def _is_staff_kind(kind: str) -> bool:
    code = str(kind or "").strip().lower()
    return code in {"staff", "employee", "teacher", "hr", "faculty"} or "staff" in code


def _is_student_kind(kind: str) -> bool:
    code = str(kind or "").strip().lower()
    return code in {"student", "pupil"} or "student" in code


def _person_key(body: dict) -> str:
    erp = str(body.get("erpCode") or body.get("employeeId") or body.get("admissionNumber") or "").strip()
    if erp:
        return f"erp:{erp}"
    pin = str(body.get("deviceUserId") or body.get("biometricPin") or "").strip()
    if pin:
        return f"pin:{pin}"
    return f"id:{body.get('id') or body.get('public_id') or ''}"


def _agent_recently_active(agents: list[dict], *, max_age_minutes: int = 30) -> list[dict]:
    """Agents with a recent heartbeat/batch — not merely historical punch totals."""
    from app.services.substitute_duties import local_now

    now = local_now()
    active = []
    for agent in agents:
        stamp = str(agent.get("lastSeenAt") or agent.get("lastBatchAt") or "").strip()
        if not stamp:
            continue
        try:
            seen = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=now.tzinfo)
            age = (now - seen.astimezone(now.tzinfo)).total_seconds()
            if age <= max_age_minutes * 60:
                active.append({**agent, "ageMinutes": round(age / 60, 1)})
        except ValueError:
            continue
    return active


def dashboard_summary(db: Session, *, audience: str = "admin") -> dict:
    """Role-oriented biometric dashboard snapshot.

    Distinguishes raw punch events from unique people and never marks a device
    online solely because historical punches exist.
    Does not convert punches into Present marks (attendance_sync stays separate).
    """
    campus_id = resolve_campus_id(db)
    today = _campus_today_iso()
    report = mapping_report(db)
    agents = agent_summaries(db, campus_id)
    recently_active_agents = _agent_recently_active(agents)
    status = status_snapshot(db)

    raw_today = 0
    latest_ingest = ""
    for rec in db.scalars(
        select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == RAW_COLLECTION)
    ).all():
        body = dict(rec.body or {})
        if str(body.get("date") or "")[:10] == today:
            raw_today += 1
        for key in ("ingestedAt", "punchedAt"):
            stamp = str(body.get(key) or "").strip()
            if stamp and stamp > latest_ingest:
                latest_ingest = stamp

    day_rows = []
    for rec in db.scalars(
        select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == PUNCH_COLLECTION)
    ).all():
        body = dict(rec.body or {})
        body["_id"] = rec.public_id
        if str(body.get("date") or "")[:10] == today:
            day_rows.append(body)

    staff_rows = [r for r in day_rows if _is_staff_kind(r.get("role") or r.get("kind") or "")]
    student_rows = [r for r in day_rows if _is_student_kind(r.get("role") or r.get("kind") or "")]
    other_rows = [r for r in day_rows if r not in staff_rows and r not in student_rows]

    def _unique(rows: list[dict]) -> int:
        return len({_person_key(r) for r in rows if _person_key(r) not in {"erp:", "pin:", "id:"}})

    def _checked_in(rows: list[dict]) -> int:
        count = 0
        for row in rows:
            status_text = str(row.get("finalStatus") or row.get("dayStatus") or row.get("biometricStatus") or "").lower()
            has_punch = bool(
                row.get("morningCheckIn")
                or row.get("afternoonCheckIn")
                or row.get("punchTime")
                or row.get("morningCheckOut")
                or row.get("afternoonCheckOut")
            )
            if status_text in {"pending mapping", "absent"} and not has_punch:
                continue
            if has_punch or status_text in {"present", "half day", "checked in", "checked out", "late", "od"}:
                count += 1
        return count

    unmapped_today = [
        r
        for r in day_rows
        if not r.get("mapped")
        or str(r.get("mappingStatus") or "").lower() == "pending"
        or str(r.get("finalStatus") or "").lower() == "pending mapping"
    ]

    error_count = len(
        db.scalars(
            select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == ERROR_COLLECTION)
        ).all()
    )

    connectivity = "pending"
    if recently_active_agents:
        connectivity = "agent_recent"
    elif status.get("realDevicePunchConfirmed"):
        connectivity = "agent_historical"
    elif status.get("punchesStored"):
        connectivity = "stored_only"

    base = {
        "asOf": utcnow().isoformat(),
        "campusId": str(campus_id),
        "timezone": settings.campus_timezone,
        "today": today,
        "admsEnabled": adms_enabled(),
        "agentEnabled": agent_enabled(),
        "liveDeviceConnectivity": connectivity,
        "realDevicePunchConfirmed": bool(status.get("realDevicePunchConfirmed")),
        "disclaimer": (
            "Counts come from stored biometric collections. "
            "Historical punches do not prove a device is online. "
            "ADMS stays off in production until explicitly approved."
        ),
        "todayRawPunches": raw_today,
        "todayUniquePeople": _unique(day_rows),
        "todayStaffPeople": _unique(staff_rows),
        "todayStudentPeople": _unique(student_rows),
        "todayOtherPeople": _unique(other_rows),
        "todayStaffCheckedIn": _checked_in(staff_rows),
        "todayStudentCheckedIn": _checked_in(student_rows),
        "todayUnmappedPeople": _unique(unmapped_today),
        "todayUnmappedDayRows": len(unmapped_today),
        "mappingsTotal": report["mappingsTotal"],
        "mappingsWithErpCode": report["mappingsWithErpCode"],
        "mappingsMissingErpCode": report["mappingsMissingErpCode"],
        "pendingPunchCount": report["pendingPunchCount"],
        "latestIngestAt": latest_ingest or None,
        "ingestErrorCount": error_count,
        "devicesKnown": len(KNOWN_DEVICES),
        "recentlyActiveAgents": len(recently_active_agents),
        "agents": agents,
        "note": status.get("note"),
    }

    audience_code = str(audience or "admin").strip().lower()
    if audience_code in {"hr", "humanresources"}:
        return {
            **base,
            "audience": "hr",
            "focus": {
                "staffPeopleToday": base["todayStaffPeople"],
                "staffCheckedInToday": base["todayStaffCheckedIn"],
                "unmappedStaffOrPins": base["todayUnmappedPeople"],
                "lastSuccessfulIngestAt": base["latestIngestAt"],
            },
        }
    if audience_code in {"director", "managingdirector", "md"}:
        return {
            **base,
            "audience": "director",
            "focus": {
                "uniquePeopleToday": base["todayUniquePeople"],
                "staffPeopleToday": base["todayStaffPeople"],
                "studentPeopleToday": base["todayStudentPeople"],
                "syncHealth": connectivity,
                "recentlyActiveAgents": base["recentlyActiveAgents"],
            },
        }
    if audience_code in {"teacher", "coordinator"}:
        # School-wide staff/device health is withheld; callers should further scope students in the UI.
        return {
            "asOf": base["asOf"],
            "campusId": base["campusId"],
            "timezone": base["timezone"],
            "today": today,
            "audience": "teacher",
            "admsEnabled": base["admsEnabled"],
            "disclaimer": (
                "Teacher view must filter biometric day rows to assigned classes only. "
                "School-wide staff and device totals are not included here."
            ),
            "todayStudentPeople": base["todayStudentPeople"],
            "todayStudentCheckedIn": base["todayStudentCheckedIn"],
            "todayUnmappedDayRows": base["todayUnmappedDayRows"],
            "pendingPunchCount": base["pendingPunchCount"],
            "latestIngestAt": base["latestIngestAt"],
        }
    return {**base, "audience": "admin"}


def import_mappings_csv_text(
    db: Session,
    campus_id: UUID,
    text: str,
    *,
    require_existing_erp: bool = True,
) -> dict:
    """Import PIN → ERP mappings from CSV. Raw punches are never deleted."""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return {"saved": 0, "rejected": [{"reason": "empty_csv"}], "mappings": []}
    field_map = {str(name or "").strip().lower(): name for name in reader.fieldnames}

    def col(*aliases: str) -> str | None:
        for alias in aliases:
            if alias.lower() in field_map:
                return field_map[alias.lower()]
        return None

    pin_col = col("deviceUserId", "biometricPin", "pin", "userid", "user id", "device user id")
    erp_col = col("erpCode", "employeeId", "admissionNumber", "employee code", "admission no", "erp")
    name_col = col("name", "employee name", "student name")
    kind_col = col("kind", "role", "type")
    sn_col = col("deviceSerial", "serial", "sn", "device sn")
    dept_col = col("department", "class", "className")
    if not pin_col:
        return {"saved": 0, "rejected": [{"reason": "missing_pin_column"}], "mappings": []}

    rows = []
    for raw in reader:
        pin = str(raw.get(pin_col) or "").strip()
        if not pin:
            continue
        rows.append(
            {
                "deviceUserId": pin,
                "erpCode": str(raw.get(erp_col) or "").strip() if erp_col else "",
                "name": str(raw.get(name_col) or "").strip() if name_col else "",
                "kind": str(raw.get(kind_col) or "Staff").strip() if kind_col else "Staff",
                "deviceSerial": str(raw.get(sn_col) or "").strip().upper() if sn_col else "",
                "department": str(raw.get(dept_col) or "").strip() if dept_col else "",
            }
        )
    result = save_mappings(db, campus_id, rows, require_existing_erp=require_existing_erp)
    result["importedRows"] = len(rows)
    return result
