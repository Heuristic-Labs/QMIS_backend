"""Student leave and Home Fun submissions stored in academics_records.

These collections are not exposed through the generic academics PUT, because
students and parents can read academics but cannot replace campus lists.
Staff leave stays on /leave-requests and is not used here.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import role_code_for
from app.models import AcademicsRecord, Student, User
from app.services.audit import write_audit
from app.services.errors import fail
from app.services.students import (
    class_key,
    ensure_staff_can_view_student,
    portal_students,
    section_key,
    staff_student_filter,
)

LEAVE_COLLECTION = "student-leave"
SUBMISSION_COLLECTION = "home-fun-submissions"
LEAVE_TYPES = {
    "Sick Leave",
    "Casual Leave",
    "Emergency Leave",
    "Personal Leave",
    "Medical Leave",
}
LEAVE_REVIEWERS = {
    "teacher",
    "coordinator",
    "principal",
    "director",
    "admin",
    "superadmin",
    "managing_director",
}
LEAVE_LEADERS = LEAVE_REVIEWERS - {"teacher", "coordinator"}
SUBMISSION_READERS = LEAVE_REVIEWERS | {"student", "parent"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_date(value: str, field: str) -> date:
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    fail(422, "validation_error", f"{field} must be a valid date.")


def _out(row: AcademicsRecord) -> dict:
    body = dict(row.body or {})
    body["id"] = row.public_id
    body["_updatedAt"] = row.updated_at.isoformat() if row.updated_at else None
    body["_createdAt"] = row.created_at.isoformat() if row.created_at else None
    return body


def _rows(db: Session, campus_id, collection: str) -> list[AcademicsRecord]:
    return list(
        db.scalars(
            select(AcademicsRecord)
            .where(AcademicsRecord.campus_id == campus_id, AcademicsRecord.collection == collection)
            .order_by(AcademicsRecord.created_at.desc())
        ).all()
    )


def _get(db: Session, campus_id, collection: str, public_id: str) -> AcademicsRecord | None:
    return db.scalar(
        select(AcademicsRecord).where(
            AcademicsRecord.campus_id == campus_id,
            AcademicsRecord.collection == collection,
            AcademicsRecord.public_id == public_id,
        )
    )


def _student_by_id(db: Session, campus_id, student_id: str) -> Student:
    try:
        uid = uuid.UUID(str(student_id))
    except (TypeError, ValueError):
        fail(404, "not_found", "Student not found.")
    student = db.get(Student, uid)
    if student is None or student.campus_id != campus_id:
        fail(404, "not_found", "Student not found.")
    return student


def _owned_students(db: Session, actor: User, role: str) -> list[Student]:
    if role in {"student", "parent"}:
        return portal_students(db, actor, role)
    return []


LEAVE_STAFF_APPLICANTS = LEAVE_LEADERS


def _resolve_applicant_student(db: Session, actor: User, role: str, student_id: str | None) -> Student:
    if role in LEAVE_STAFF_APPLICANTS:
        if not student_id:
            fail(422, "validation_error", "Select the student for this leave request.")
        return _student_by_id(db, actor.campus_id, student_id)
    owned = _owned_students(db, actor, role)
    if not owned:
        fail(403, "forbidden", "Only a student, linked parent or authorized staff can apply for student leave.")
    if student_id:
        match = next((row for row in owned if str(row.id) == str(student_id)), None)
        if match is None:
            fail(403, "forbidden", "You can apply only for your own student record.")
        return match
    if len(owned) == 1:
        return owned[0]
    fail(422, "validation_error", "Select the student for this leave request.")


def _can_review_student(db: Session, actor: User, role: str, student: Student) -> bool:
    if role in LEAVE_LEADERS:
        return True
    if role in {"teacher", "coordinator"}:
        allowed = staff_student_filter(db, actor, role)
        return bool(allowed and allowed(student))
    return False


def _visible_leave(db: Session, actor: User, role: str, body: dict) -> bool:
    if role in {"student", "parent"}:
        owned = {str(row.id) for row in _owned_students(db, actor, role)}
        return str(body.get("studentId") or "") in owned
    if role in LEAVE_LEADERS:
        return True
    if role in {"teacher", "coordinator"}:
        student_id = str(body.get("studentId") or "")
        if not student_id:
            return False
        try:
            student = _student_by_id(db, actor.campus_id, student_id)
        except Exception:
            return False
        return _can_review_student(db, actor, role, student)
    return False


def list_student_leave(db: Session, actor: User) -> list[dict]:
    role = role_code_for(db, actor)
    if role not in LEAVE_REVIEWERS | {"student", "parent"}:
        fail(403, "forbidden", "You are not allowed to view student leave.")
    return [_out(row) for row in _rows(db, actor.campus_id, LEAVE_COLLECTION) if _visible_leave(db, actor, role, row.body or {})]


def create_student_leave(db: Session, actor: User, payload: dict) -> dict:
    role = role_code_for(db, actor)
    student = _resolve_applicant_student(db, actor, role, payload.get("studentId"))
    leave_type = str(payload.get("leaveType") or "").strip()
    reason = str(payload.get("reason") or "").strip()
    if leave_type not in LEAVE_TYPES:
        fail(422, "validation_error", "Select a valid leave type.")
    if len(reason) < 3:
        fail(422, "validation_error", "Enter a reason for the leave.")
    start = _parse_date(payload.get("fromDate"), "From date")
    end = _parse_date(payload.get("toDate"), "To date")
    if end < start:
        fail(422, "validation_error", "To date cannot be before from date.")
    public_id = f"SLV-{uuid.uuid4().hex[:10].upper()}"
    body = {
        "id": public_id,
        "studentId": str(student.id),
        "studentName": student.full_name,
        "admissionNumber": student.admission_number,
        "className": student.class_name or "",
        "section": student.section or "",
        "leaveType": leave_type,
        "fromDate": start.isoformat(),
        "toDate": end.isoformat(),
        "reason": reason,
        "status": "Pending",
        "appliedByUserId": str(actor.id),
        "appliedByRole": role,
        "appliedAt": _now().isoformat(),
        "reviewerName": "",
        "reviewNote": "",
        "reviewedAt": None,
    }
    row = AcademicsRecord(
        campus_id=actor.campus_id,
        collection=LEAVE_COLLECTION,
        public_id=public_id,
        body=body,
        created_by=actor.id,
    )
    db.add(row)
    write_audit(
        db,
        action="STUDENT_LEAVE_APPLIED",
        entity_type="student_leave",
        entity_id=public_id,
        actor_id=actor.id,
        campus_id=actor.campus_id,
        details=student.admission_number,
    )
    db.commit()
    db.refresh(row)
    return _out(row)


def decide_student_leave(db: Session, actor: User, leave_id: str, payload: dict) -> dict:
    role = role_code_for(db, actor)
    if role not in LEAVE_REVIEWERS:
        fail(403, "forbidden", "You are not allowed to review student leave.")
    row = _get(db, actor.campus_id, LEAVE_COLLECTION, leave_id)
    if row is None:
        fail(404, "not_found", "Student leave request not found.")
    body = dict(row.body or {})
    student = _student_by_id(db, actor.campus_id, str(body.get("studentId") or ""))
    if not _can_review_student(db, actor, role, student):
        fail(403, "forbidden", "This student is outside your assigned classes.")
    if str(body.get("status") or "") != "Pending":
        fail(409, "conflict", "This leave request has already been decided.")
    decision = str(payload.get("status") or "").strip()
    if decision not in {"Approved", "Rejected"}:
        fail(422, "validation_error", "Decision must be Approved or Rejected.")
    note = str(payload.get("reviewNote") or "").strip()
    if decision == "Rejected" and len(note) < 3:
        fail(422, "validation_error", "Enter a rejection reason.")
    body["status"] = decision
    body["reviewNote"] = note
    body["reviewerName"] = actor.email
    body["reviewerRole"] = role
    body["reviewedAt"] = _now().isoformat()
    row.body = body
    row.updated_at = _now()
    write_audit(
        db,
        action="STUDENT_LEAVE_DECIDED",
        entity_type="student_leave",
        entity_id=leave_id,
        actor_id=actor.id,
        campus_id=actor.campus_id,
        details=decision,
    )
    db.commit()
    db.refresh(row)
    return _out(row)


def _assignment(db: Session, campus_id, assignment_id: str) -> dict:
    row = _get(db, campus_id, "home-fun", assignment_id)
    if row is None:
        fail(404, "not_found", "Home Fun assignment not found.")
    return dict(row.body or {})


def _assignment_matches_student(assignment: dict, student: Student) -> bool:
    if class_key(assignment.get("className")) != class_key(student.class_name):
        return False
    assignment_section = section_key(assignment.get("section"))
    if not assignment_section:
        return True
    return assignment_section == section_key(student.section)


def _due_passed(due: str) -> bool:
    text = str(due or "").strip()
    if not text:
        return False
    try:
        return _parse_date(text, "Due date") < date.today()
    except Exception:
        return False


def _visible_submission(db: Session, actor: User, role: str, body: dict) -> bool:
    if role in {"student", "parent"}:
        owned = {str(row.id) for row in _owned_students(db, actor, role)}
        return str(body.get("studentId") or "") in owned
    if role in LEAVE_LEADERS:
        return True
    if role in {"teacher", "coordinator"}:
        student_id = str(body.get("studentId") or "")
        if not student_id:
            return False
        try:
            student = _student_by_id(db, actor.campus_id, student_id)
            ensure_staff_can_view_student(db, actor, student, role)
            return True
        except Exception:
            return False
    return False


def list_home_fun_submissions(db: Session, actor: User, assignment_id: str | None = None) -> list[dict]:
    role = role_code_for(db, actor)
    if role not in SUBMISSION_READERS:
        fail(403, "forbidden", "You are not allowed to view Home Fun submissions.")
    items = []
    for row in _rows(db, actor.campus_id, SUBMISSION_COLLECTION):
        body = row.body or {}
        if assignment_id and str(body.get("assignmentId") or "") != str(assignment_id):
            continue
        if _visible_submission(db, actor, role, body):
            items.append(_out(row))
    return items


def submit_home_fun(db: Session, actor: User, payload: dict) -> dict:
    role = role_code_for(db, actor)
    student = _resolve_applicant_student(db, actor, role, payload.get("studentId"))
    assignment_id = str(payload.get("assignmentId") or "").strip()
    if not assignment_id:
        fail(422, "validation_error", "Assignment id is required.")
    assignment = _assignment(db, actor.campus_id, assignment_id)
    if not _assignment_matches_student(assignment, student):
        fail(403, "forbidden", "This assignment is not for the student's class.")
    file_name = str(payload.get("fileName") or "").strip()
    if not file_name:
        fail(422, "validation_error", "Upload the assignment file before submitting.")
    existing = next(
        (
            row
            for row in _rows(db, actor.campus_id, SUBMISSION_COLLECTION)
            if str((row.body or {}).get("assignmentId") or "") == assignment_id
            and str((row.body or {}).get("studentId") or "") == str(student.id)
        ),
        None,
    )
    if existing is not None and str((existing.body or {}).get("reviewStatus") or "") == "Reviewed":
        fail(409, "conflict", "This submission has already been reviewed.")
    is_late = _due_passed(str(assignment.get("dueDate") or payload.get("dueDate") or ""))
    public_id = existing.public_id if existing is not None else f"HFS-{uuid.uuid4().hex[:10].upper()}"
    body = {
        "id": public_id,
        "assignmentId": assignment_id,
        "assignmentTitle": str(assignment.get("assignmentTitle") or payload.get("assignmentTitle") or ""),
        "studentId": str(student.id),
        "studentName": student.full_name,
        "className": student.class_name or "",
        "section": student.section or "",
        "fileName": file_name,
        "fileSize": str(payload.get("fileSize") or ""),
        "fileId": str(payload.get("fileId") or ""),
        "additionalNote": str(payload.get("additionalNote") or "").strip(),
        "submittedAt": _now().isoformat(),
        "isLate": is_late,
        "status": "Late" if is_late else "Submitted",
        "reviewStatus": "Pending",
        "reviewNote": "",
        "submittedByUserId": str(actor.id),
    }
    if existing is None:
        row = AcademicsRecord(
            campus_id=actor.campus_id,
            collection=SUBMISSION_COLLECTION,
            public_id=public_id,
            body=body,
            created_by=actor.id,
        )
        db.add(row)
    else:
        existing.body = body
        existing.updated_at = _now()
        row = existing
    write_audit(
        db,
        action="HOME_FUN_SUBMITTED",
        entity_type="home_fun_submission",
        entity_id=public_id,
        actor_id=actor.id,
        campus_id=actor.campus_id,
        details=assignment_id,
    )
    db.commit()
    db.refresh(row)
    return _out(row)


def review_home_fun_submission(db: Session, actor: User, submission_id: str, payload: dict) -> dict:
    role = role_code_for(db, actor)
    if role not in LEAVE_REVIEWERS:
        fail(403, "forbidden", "You are not allowed to review Home Fun submissions.")
    row = _get(db, actor.campus_id, SUBMISSION_COLLECTION, submission_id)
    if row is None:
        fail(404, "not_found", "Submission not found.")
    body = dict(row.body or {})
    student = _student_by_id(db, actor.campus_id, str(body.get("studentId") or ""))
    if role in {"teacher", "coordinator"}:
        ensure_staff_can_view_student(db, actor, student, role)
    body["reviewStatus"] = "Reviewed"
    body["reviewNote"] = str(payload.get("reviewNote") or "").strip()
    body["reviewedBy"] = actor.email
    body["reviewedAt"] = _now().isoformat()
    row.body = body
    row.updated_at = _now()
    write_audit(
        db,
        action="HOME_FUN_REVIEWED",
        entity_type="home_fun_submission",
        entity_id=submission_id,
        actor_id=actor.id,
        campus_id=actor.campus_id,
        details=str(body.get("assignmentId") or ""),
    )
    db.commit()
    db.refresh(row)
    return _out(row)


def submission_access(db: Session, actor: User, submission_id: str) -> tuple[str, bool, bool]:
    """File access for a Home Fun submission: owner may upload; visible readers may download."""
    role = role_code_for(db, actor)
    row = _get(db, actor.campus_id, SUBMISSION_COLLECTION, submission_id)
    if row is None:
        fail(404, "not_found", "Submission not found.")
    body = row.body or {}
    visible = _visible_submission(db, actor, role, body)
    owned = str(body.get("studentId") or "") in {str(item.id) for item in _owned_students(db, actor, role)}
    can_upload = owned and str(body.get("reviewStatus") or "") != "Reviewed"
    return row.public_id, visible, can_upload
