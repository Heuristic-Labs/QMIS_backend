from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.deps import get_current_user, require_permission
from app.models import User
from app.services import academics_collections as svc
from app.services import student_portal_records as portal_svc

router = APIRouter(prefix="/api/v1/academics", tags=["academics"])


@router.get("/student-leave")
def list_student_leave_route(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    return portal_svc.list_student_leave(db, user)


@router.post("/student-leave", status_code=201)
def create_student_leave_route(
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    return portal_svc.create_student_leave(db, user, body)


@router.patch("/student-leave/{leave_id}")
def decide_student_leave_route(
    leave_id: str,
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    return portal_svc.decide_student_leave(db, user, leave_id, body)


@router.get("/home-fun-submissions")
def list_home_fun_submissions_route(
    assignmentId: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    return portal_svc.list_home_fun_submissions(db, user, assignmentId)


@router.post("/home-fun-submissions", status_code=201)
def submit_home_fun_route(
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    return portal_svc.submit_home_fun(db, user, body)


@router.patch("/home-fun-submissions/{submission_id}")
def review_home_fun_submission_route(
    submission_id: str,
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    return portal_svc.review_home_fun_submission(db, user, submission_id, body)


@router.get("/{collection}")
def list_route(
    collection: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("academics.read")),
) -> list[dict]:
    return svc.list_records(db, user, collection)


@router.put("/{collection}")
def replace_route(
    collection: str,
    items: list[Any] = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("academics.write")),
) -> list[dict]:
    return svc.replace_records(db, user, collection, items)


@router.patch("/extra-classes/{record_id}")
def update_extra_class_route(
    record_id: str,
    patch: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("academics.write")),
) -> dict:
    return svc.update_extra_class(db, user, record_id, patch)


@router.delete("/{collection}/{record_id}")
def delete_route(
    collection: str,
    record_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("academics.write")),
) -> dict:
    return svc.delete_record(db, user, collection, record_id)
