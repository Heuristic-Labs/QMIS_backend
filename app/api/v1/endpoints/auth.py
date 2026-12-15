from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.deps import get_current_user
from app.models import User
from app.schemas.phase0 import (
    ChangePasswordRequest,
    LoginRequest,
    MeResponse,
    MyProfileOut,
    MyProfileUpdate,
    OtpChallengeRequest,
    OtpVerifyRequest,
    TokenResponse,
)
from app.services.auth import (
    change_password,
    get_my_profile,
    login,
    me_payload,
    start_otp,
    update_my_profile,
    verify_otp,
)
from app.services.auth_guard import client_ip

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
def login_route(body: LoginRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    return login(db, body.email, body.password, client_ip(request))


@router.post("/otp/challenge")
def otp_challenge(body: OtpChallengeRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    return start_otp(db, body.email, client_ip(request))


@router.post("/otp/verify", response_model=TokenResponse)
def otp_verify(body: OtpVerifyRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    return verify_otp(db, body.email, body.code, client_ip(request))


@router.post("/change-password")
def change_password_route(
    body: ChangePasswordRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return change_password(db, user, body.current_password, body.new_password, client_ip(request))


@router.post("/logout")
def logout_route(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """Audit the sign-out. Tokens are stateless JWTs, so the client must discard its token."""
    from app.services.audit import write_audit

    write_audit(db, action="LOGOUT", entity_type="user", entity_id=str(user.id), actor_id=user.id,
                campus_id=user.campus_id)
    db.commit()
    return {"ok": True}


@router.get("/me", response_model=MeResponse)
def me_route(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    return me_payload(db, user)


@router.get("/profile", response_model=MyProfileOut)
def get_profile_route(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    return get_my_profile(db, user)


@router.patch("/profile", response_model=MyProfileOut)
def update_profile_route(
    body: MyProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    changes = body.model_dump(exclude_unset=True)
    return update_my_profile(db, user, changes)
