"""ProTrack365 proxy endpoints for Transport Manager + Parent/Student track views."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.deps import get_current_user, role_code_for
from app.models import User
from app.services import protrack as svc
from app.services import protrack_access as access
from app.services.errors import fail

router = APIRouter(prefix="/api/v1/protrack", tags=["protrack"])

_ALLOWED = {
    "admin",
    "superadmin",
    "managing_director",
    "transportmanager",
    "driver",
    "principal",
    "director",
    "jointdirector",
    "parent",
    "student",
    "prm",
}
_ADMIN_PANELS = {
    "admin",
    "superadmin",
    "managing_director",
    "transportmanager",
    "driver",
    "principal",
    "director",
    "jointdirector",
    "prm",
}
_PARENT_PANELS = {"parent", "student"}
_FLEET_DEVICE_ROLES = access.FLEET_ROLES


def _ensure_allowed(db: Session, user: User) -> str:
    code = role_code_for(db, user)
    if code not in _ALLOWED:
        fail(403, "forbidden", "You are not allowed to use bus tracking.")
    return code


def _panel_for(code: str, requested: str | None) -> str:
    requested = (requested or "").strip().lower()
    if requested in {"admin", "parent"}:
        if requested == "admin" and code not in _ADMIN_PANELS:
            fail(403, "forbidden", "Only transport/admin roles may use the ProTrack admin panel.")
        if requested == "parent" and code not in _PARENT_PANELS | _ADMIN_PANELS:
            fail(403, "forbidden", "Only parent/student (or admin) may use the ProTrack parent panel.")
        return requested
    if code in _PARENT_PANELS:
        return "parent" if svc.status_summary()["parentConfigured"] else "admin"
    return "admin"


@router.get("/status")
def status_route(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    code = _ensure_allowed(db, user)
    return svc.public_status(include_accounts=code in _FLEET_DEVICE_ROLES)


@router.get("/devices")
def devices_route(
    panel: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    code = _ensure_allowed(db, user)
    if code not in _FLEET_DEVICE_ROLES:
        fail(403, "forbidden", "Device discovery is limited to transport staff.")
    return svc.list_devices(_panel_for(code, panel))


@router.get("/track")
def track_route(
    imeis: str = Query(..., description="Comma-separated IMEI list"),
    panel: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    code = _ensure_allowed(db, user)
    parts = [part.strip() for part in imeis.split(",") if part.strip()]
    allowed = access.filter_requested_imeis(db, user, parts)
    rows = svc.track_imeis(allowed, _panel_for(code, panel))
    normalized = [row for row in (svc.normalize_track_row(item) for item in rows) if row]
    if rows and not normalized:
        fail(502, "invalid_vendor_response", "The GPS vendor returned positions that could not be used.")
    return normalized


@router.get("/fleet")
def fleet_route(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    _ensure_allowed(db, user)
    return access.fleet_snapshot(db, user)


@router.get("/vehicles/{vehicle_id}")
def vehicle_route(
    vehicle_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    _ensure_allowed(db, user)
    return access.vehicle_snapshot(db, user, vehicle_id)


@router.get("/my-bus")
def my_bus_route(
    studentId: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    _ensure_allowed(db, user)
    return access.my_bus_snapshot(db, user, studentId)


@router.get("/driver")
def driver_route(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    _ensure_allowed(db, user)
    return access.driver_snapshot(db, user)
