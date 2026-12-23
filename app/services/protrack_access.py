"""Authorized GPS lookups. Clients never choose an arbitrary IMEI."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.deps import role_code_for
from app.models import User
from app.services import ops_collections as ops
from app.services import protrack as vendor
from app.services.errors import fail

FLEET_ROLES = {
    "admin",
    "superadmin",
    "managing_director",
    "transportmanager",
    "principal",
    "director",
    "jointdirector",
    "prm",
}
PARENT_ROLES = {"parent", "student"}
DRIVER_ROLES = {"driver"}
ROUTE11_IMEI = "355710090438966"


def _code(db: Session, actor: User) -> str:
    return role_code_for(db, actor)


def _looks_like_uuid(value: str) -> bool:
    text = str(value or "")
    return len(text) == 36 and text.count("-") == 4


def _imei_of(row: dict | None) -> str:
    return ops._gps_imei(row)


def _plate(row: dict | None) -> str:
    return ops._plate_key((row or {}).get("vehicleNumber") or (row or {}).get("vehicle"))


def _campus_rows(db: Session, actor: User, collection: str) -> list[dict]:
    return ops._rows(db, actor, collection)


def _vehicle_index(vehicles: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    by_id = {str(row.get("id") or ""): row for row in vehicles if row.get("id")}
    by_plate = {_plate(row): row for row in vehicles if _plate(row)}
    return by_id, by_plate


def _resolve_vehicle(row: dict, vehicles_by_id: dict[str, dict], vehicles_by_plate: dict[str, dict]) -> dict | None:
    vehicle_id = str(row.get("vehicleId") or "").strip()
    if vehicle_id and vehicle_id in vehicles_by_id:
        return vehicles_by_id[vehicle_id]
    plate = _plate(row)
    if plate and plate in vehicles_by_plate:
        return vehicles_by_plate[plate]
    return None


def _assignment_for_student(payload: dict, student_id: str | None) -> dict | None:
    assignments = list(payload.get("assignments") or [])
    if not assignments:
        return None
    if not student_id:
        return assignments[0] if len(assignments) == 1 else None
    wanted = str(student_id).strip()
    for row in assignments:
        keys = {
            str(row.get("studentId") or "").strip(),
            str(row.get("student_id") or "").strip(),
            str(row.get("admissionNumber") or "").strip(),
            str(row.get("admissionNo") or "").strip(),
        }
        if wanted in keys:
            return row
    return None


def allowed_imeis(db: Session, actor: User) -> set[str]:
    code = _code(db, actor)
    if code in FLEET_ROLES:
        imeis: set[str] = set()
        for row in _campus_rows(db, actor, "transport-vehicles") + _campus_rows(db, actor, "transport-routes"):
            imei = _imei_of(row)
            if imei:
                imeis.add(imei)
        return imeis
    if code in PARENT_ROLES:
        payload = ops.my_transport(db, actor)
        imeis = set()
        for row in list(payload.get("assignments") or []) + list(payload.get("routes") or []):
            imei = _imei_of(row)
            if imei:
                imeis.add(imei)
        return imeis
    if code in DRIVER_ROLES:
        vehicle = driver_vehicle(db, actor)
        imei = _imei_of(vehicle)
        return {imei} if imei else set()
    return set()


def driver_vehicle(db: Session, actor: User) -> dict | None:
    if _code(db, actor) != "driver":
        return None
    scope = ops._driver_scope(db, actor) or {}
    vehicles = _campus_rows(db, actor, "transport-vehicles")
    routes = _campus_rows(db, actor, "transport-routes")
    vehicles_by_id, vehicles_by_plate = _vehicle_index(vehicles)
    plates = scope.get("vehicles") or set()
    for vehicle in vehicles:
        if _plate(vehicle) in plates:
            return ops._with_gps_imei(vehicle, vehicles_by_id, vehicles_by_plate)
    route_names = scope.get("routes") or set()
    for route in routes:
        name = str(route.get("routeName") or route.get("routeAssigned") or "").strip().lower()
        if name and name in route_names:
            vehicle = _resolve_vehicle(route, vehicles_by_id, vehicles_by_plate)
            if vehicle:
                return ops._with_gps_imei(vehicle, vehicles_by_id, vehicles_by_plate)
            return ops._with_gps_imei(route, vehicles_by_id, vehicles_by_plate)
    return None


def _vendor_devices() -> tuple[list[dict], str | None]:
    try:
        return vendor.list_devices("admin"), None
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
        return [], str(detail.get("code") or detail.get("message") or "protrack_error")


def _track_allowed(imeis: list[str], panel: str) -> tuple[dict[str, dict], str | None]:
    clean = [imei for imei in imeis if imei]
    if not clean:
        return {}, None
    try:
        rows = vendor.track_imeis(clean, panel)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
        return {}, str(detail.get("code") or "protrack_error")
    mapped: dict[str, dict] = {}
    invalid = False
    for row in rows:
        normalized = vendor.normalize_track_row(row)
        if not normalized:
            invalid = True
            continue
        imei = str(normalized.get("imei") or "").strip()
        if imei:
            mapped[imei] = normalized
    if invalid and not mapped:
        return {}, "invalid_vendor_response"
    return mapped, None


def _position_state(imei: str, mapping_status: str, track: dict | None, vendor_error: str | None) -> str:
    if mapping_status == "unmapped":
        return "unmapped"
    if mapping_status == "vendor_unavailable":
        return "vendor_unavailable"
    if vendor_error == "protrack_not_configured":
        return "not_configured"
    if vendor_error:
        return "vendor_error"
    if not track:
        return "no_position"
    if track.get("stale"):
        return "stale"
    if not track.get("online"):
        return "offline"
    return "live"


def _public_vehicle(vehicle: dict | None, route: dict | None, track: dict | None, mapping_status: str, state: str) -> dict:
    source = vehicle or route or {}
    return {
        "vehicleId": source.get("id") or (route or {}).get("vehicleId") or "",
        "vehicleNumber": source.get("vehicleNumber") or (route or {}).get("vehicleNumber") or "",
        "routeId": (route or {}).get("id") or "",
        "routeName": (route or {}).get("routeName") or source.get("routeName") or "",
        "driverName": source.get("driverName") or (route or {}).get("driverName") or "",
        "imei": _imei_of(source) or _imei_of(route),
        "vendorAccounts": vendor.imei_vendor_accounts(_imei_of(source) or _imei_of(route)),
        "duplicateImei": len(vendor.imei_vendor_accounts(_imei_of(source) or _imei_of(route))) > 1,
        "mappingStatus": mapping_status,
        "state": state,
        "latitude": None if not track else track.get("latitude"),
        "longitude": None if not track else track.get("longitude"),
        "speed": None if not track else track.get("speed"),
        "gpstime": None if not track else track.get("gpstime"),
        "online": bool(track and track.get("online")),
        "stale": bool(track and track.get("stale")),
        "moving": bool(track and track.get("moving")),
        "datastatus": None if not track else track.get("datastatus"),
        "eta": None,
        "etaAvailable": False,
    }


def _mapping_status(imei: str, vendor_imeis: set[str] | None) -> str:
    if not imei:
        return "unmapped"
    if imei == ROUTE11_IMEI and (vendor_imeis is None or imei not in vendor_imeis):
        return "vendor_unavailable"
    if vendor_imeis is not None and imei not in vendor_imeis:
        return "vendor_unavailable"
    return "mapped"


def fleet_snapshot(db: Session, actor: User) -> dict:
    code = _code(db, actor)
    if code not in FLEET_ROLES:
        fail(403, "forbidden", "Only transport staff may view the fleet GPS list.")

    vehicles = _campus_rows(db, actor, "transport-vehicles")
    routes = _campus_rows(db, actor, "transport-routes")
    vehicles_by_id, vehicles_by_plate = _vehicle_index(vehicles)
    status = vendor.public_status(include_accounts=True)
    devices, device_error = ([], "protrack_not_configured") if not status["configured"] else _vendor_devices()
    vendor_imeis = {str(row.get("imei") or "").strip() for row in devices if row.get("imei")} if devices or not device_error else None

    rows: list[dict] = []
    imeis: list[str] = []
    prepared: list[tuple[dict | None, dict | None, str, str]] = []
    seen_vehicle_ids: set[str] = set()

    for route in routes:
        vehicle = _resolve_vehicle(route, vehicles_by_id, vehicles_by_plate)
        source = vehicle or route
        vehicle_id = str((vehicle or {}).get("id") or route.get("vehicleId") or route.get("id") or "")
        if vehicle_id:
            seen_vehicle_ids.add(vehicle_id)
        imei = _imei_of(route) or _imei_of(vehicle)
        mapping = _mapping_status(imei, vendor_imeis if status["configured"] and device_error is None else None)
        prepared.append((vehicle, route, imei, mapping))
        if imei and mapping == "mapped":
            imeis.append(imei)

    for vehicle in vehicles:
        vehicle_id = str(vehicle.get("id") or "")
        if vehicle_id and vehicle_id in seen_vehicle_ids:
            continue
        imei = _imei_of(vehicle)
        mapping = _mapping_status(imei, vendor_imeis if status["configured"] and device_error is None else None)
        prepared.append((vehicle, None, imei, mapping))
        if imei and mapping == "mapped":
            imeis.append(imei)

    tracks, track_error = ({}, device_error or ("protrack_not_configured" if not status["configured"] else None))
    if imeis and status["configured"] and not device_error:
        tracks, track_error = _track_allowed(imeis, "admin")

    vendor_error = device_error or track_error
    for vehicle, route, imei, mapping in prepared:
        track = tracks.get(imei) if mapping == "mapped" else None
        state = _position_state(imei, mapping, track, vendor_error if mapping == "mapped" else None)
        rows.append(_public_vehicle(vehicle, route, track, mapping, state))

    rows.sort(key=lambda row: (str(row.get("routeName") or ""), str(row.get("vehicleNumber") or "")))
    return {
        "configured": status["configured"],
        "vendorError": vendor_error,
        "vehicles": rows,
        "unmappedCount": sum(1 for row in rows if row["mappingStatus"] != "mapped"),
        "duplicateImeis": {
            imei: accounts
            for imei, accounts in vendor.duplicate_imeis().items()
            if imei in {str(row.get("imei") or "") for row in rows}
        },
    }


def vehicle_snapshot(db: Session, actor: User, vehicle_id: str) -> dict:
    code = _code(db, actor)
    wanted = str(vehicle_id or "").strip()
    if not wanted:
        fail(422, "invalid_body", "Vehicle id is required.")

    if code in PARENT_ROLES:
        fail(403, "forbidden", "Parents and students may only track their assigned bus.")
    if code in DRIVER_ROLES:
        assigned = driver_vehicle(db, actor)
        assigned_ids = {
            str((assigned or {}).get("id") or ""),
            str((assigned or {}).get("vehicleId") or ""),
        }
        if wanted not in assigned_ids:
            fail(403, "forbidden", "Drivers may only track their assigned vehicle.")
        return driver_snapshot(db, actor)
    if code not in FLEET_ROLES:
        fail(403, "forbidden", "You are not allowed to track this vehicle.")

    fleet = fleet_snapshot(db, actor)
    for row in fleet["vehicles"]:
        if str(row.get("vehicleId") or "") == wanted or str(row.get("routeId") or "") == wanted:
            return {"configured": fleet["configured"], "vendorError": fleet["vendorError"], "vehicle": row}
    fail(404, "not_found", "That vehicle is not in the transport fleet.")


def my_bus_snapshot(db: Session, actor: User, student_id: str | None = None) -> dict:
    code = _code(db, actor)
    if code not in PARENT_ROLES:
        fail(403, "forbidden", "Parent or student role required.")

    payload = ops.my_transport(db, actor)
    if student_id:
        from app.services.finance import _child_student_ids_for_actor
        from app.models import Student
        from sqlalchemy import select

        allowed_ids = _child_student_ids_for_actor(db, actor)
        if str(student_id) not in allowed_ids:
            students = db.scalars(select(Student).where(Student.campus_id == actor.campus_id)).all()
            match = next((row for row in students if str(row.id) == str(student_id) or str(row.admission_number) == str(student_id)), None)
            if match is None or str(match.id) not in allowed_ids:
                fail(403, "forbidden", "You can only track the bus assigned to your own student.")
            student_id = str(match.id)

    assignment = _assignment_for_student(payload, student_id)
    if assignment is None and student_id:
        from app.models import Student

        student = None
        if _looks_like_uuid(student_id):
            import uuid as uuid_lib
            try:
                student = db.get(Student, uuid_lib.UUID(str(student_id)))
            except ValueError:
                student = None
        if student is None:
            from sqlalchemy import select
            student = db.scalar(select(Student).where(Student.admission_number == str(student_id)))
        if student is not None:
            assignment = _assignment_for_student(payload, str(student.id)) or _assignment_for_student(
                payload, str(student.admission_number or "")
            )
    if assignment is None and not student_id and len(payload.get("assignments") or []) == 1:
        assignment = (payload.get("assignments") or [None])[0]
    if not payload.get("assignments"):
        return {
            "assigned": False,
            "state": "no_assignment",
            "message": "No bus is assigned to this student.",
            "vehicle": None,
        }
    if assignment is None:
        return {
            "assigned": False,
            "state": "no_assignment",
            "message": "Select the student whose bus you want to track.",
            "vehicle": None,
        }

    vehicles = list(payload.get("vehicles") or [])
    routes = list(payload.get("routes") or [])
    vehicles_by_id, vehicles_by_plate = _vehicle_index(vehicles)
    vehicle = _resolve_vehicle(assignment, vehicles_by_id, vehicles_by_plate)
    route = next((row for row in routes if str(row.get("id") or "") == str(assignment.get("routeId") or "")), None)
    imei = _imei_of(assignment) or _imei_of(route) or _imei_of(vehicle)
    status = vendor.public_status(include_accounts=False)
    mapping = "unmapped" if not imei else "mapped"
    track = None
    vendor_error = None
    if mapping == "mapped" and status["configured"]:
        devices, device_error = _vendor_devices()
        vendor_imeis = {str(row.get("imei") or "").strip() for row in devices if row.get("imei")}
        if device_error:
            vendor_error = device_error
        elif imei not in vendor_imeis:
            mapping = "vendor_unavailable"
        else:
            tracks, vendor_error = _track_allowed([imei], "parent")
            track = tracks.get(imei)
    elif not status["configured"]:
        vendor_error = "protrack_not_configured"

    state = "no_assignment" if not assignment else _position_state(imei, mapping, track, vendor_error)
    public = _public_vehicle(vehicle or assignment, route, track, mapping, state)
    # Parents/students never receive a free-form IMEI they could reuse against /track.
    public.pop("imei", None)
    public.pop("vendorAccounts", None)
    public.pop("duplicateImei", None)
    return {
        "assigned": True,
        "configured": status["configured"],
        "vendorError": vendor_error,
        "state": state,
        "studentId": assignment.get("studentId") or student_id or "",
        "assignment": {
            "routeName": assignment.get("routeName") or (route or {}).get("routeName") or "",
            "vehicleNumber": assignment.get("vehicleNumber") or public.get("vehicleNumber") or "",
            "driverName": assignment.get("driverName") or public.get("driverName") or "",
            "driverContact": assignment.get("driverContact") or (route or {}).get("driverContact") or "",
            "pickupLocation": assignment.get("startLocation") or assignment.get("pickupLocation") or (route or {}).get("startLocation") or "",
            "dropLocation": assignment.get("dropLocation") or assignment.get("endLocation") or (route or {}).get("endLocation") or "",
            "pickUpTime": assignment.get("pickUpTime") or (route or {}).get("pickUpTime") or "",
            "dropTime": assignment.get("dropTime") or (route or {}).get("dropTime") or "",
        },
        "vehicle": public,
        "activeDuties": payload.get("activeDuties") or [],
    }


def driver_snapshot(db: Session, actor: User) -> dict:
    if _code(db, actor) != "driver":
        fail(403, "forbidden", "Driver role required.")
    vehicle = driver_vehicle(db, actor)
    if not vehicle:
        return {
            "assigned": False,
            "state": "no_assignment",
            "message": "No vehicle is assigned to this driver.",
            "vehicle": None,
        }
    imei = _imei_of(vehicle)
    status = vendor.public_status(include_accounts=False)
    mapping = "unmapped" if not imei else "mapped"
    track = None
    vendor_error = None
    if mapping == "mapped" and status["configured"]:
        devices, device_error = _vendor_devices()
        vendor_imeis = {str(row.get("imei") or "").strip() for row in devices if row.get("imei")}
        if device_error:
            vendor_error = device_error
        elif imei not in vendor_imeis:
            mapping = "vendor_unavailable"
        else:
            tracks, vendor_error = _track_allowed([imei], "admin")
            track = tracks.get(imei)
    elif not status["configured"]:
        vendor_error = "protrack_not_configured"
    state = _position_state(imei, mapping, track, vendor_error)
    public = _public_vehicle(vehicle, None, track, mapping, state)
    public.pop("imei", None)
    public.pop("vendorAccounts", None)
    public.pop("duplicateImei", None)
    return {
        "assigned": True,
        "configured": status["configured"],
        "vendorError": vendor_error,
        "state": state,
        "vehicle": public,
    }


def filter_requested_imeis(db: Session, actor: User, imeis: list[str]) -> list[str]:
    allowed = allowed_imeis(db, actor)
    requested = [str(imei).strip() for imei in imeis if str(imei).strip()]
    denied = [imei for imei in requested if imei not in allowed]
    if denied:
        fail(403, "forbidden", "You are not allowed to track that GPS device.")
    if not requested:
        fail(422, "invalid_body", "Provide at least one IMEI.")
    return requested
