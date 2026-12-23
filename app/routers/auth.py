"""Auth: register / login / me / change password + admin user management."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..deps import get_current_user, get_db, get_settings_dep, require_admin
from ..models import User
from ..observability import audit
from ..schemas import (
    ChangePasswordIn, LoginIn, RegisterIn, RoleUpdateIn, TokenOut, UserActiveIn, UserOut,
)
from ..security import create_token, hash_password, verify_dummy, verify_password

router = APIRouter(tags=["auth"])


def _login_key(request: Request, email: str) -> tuple[str, str]:
    return (request.client.host if request.client else "unknown", email)


def _token_for(user: User, settings) -> TokenOut:
    return TokenOut(access_token=create_token(
        user.id, user.password_hash, settings.jwt_secret, settings.jwt_expire_minutes))


@router.post("/auth/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(body: RegisterIn, db=Depends(get_db)):
    """New accounts are always 'student'. Admin promotes reviewers/admins."""
    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    user = User(name=body.name, email=body.email,
                password_hash=hash_password(body.password), role="student")
    db.add(user)
    try:
        db.commit()
    except IntegrityError:  # the same email registered a moment ago
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered") from None
    db.refresh(user)
    return user


@router.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db=Depends(get_db),
          settings=Depends(get_settings_dep)):
    limiter = request.app.state.login_limiter
    key = _login_key(request, body.email)
    limiter.check(key)
    user = db.scalar(select(User).where(User.email == body.email))
    if user is None:
        verify_dummy(body.password)  # same hashing time: no email enumeration
        valid = False
    else:
        valid = verify_password(body.password, user.password_hash) and user.is_active
    if not valid:
        limiter.record(key)
        audit("login_failed", user_id=user.id if user else None, ip=key[0])
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong email or password")
    limiter.clear(key)
    audit("login_ok", user_id=user.id, ip=key[0])
    return _token_for(user, settings)


@router.post("/auth/change-password", response_model=TokenOut)
def change_password(body: ChangePasswordIn, request: Request,
                    user: User = Depends(get_current_user), db=Depends(get_db),
                    settings=Depends(get_settings_dep)):
    """Change your own password. Every older token stops working immediately;
    the response holds a fresh one so this device stays logged in.

    A wrong current password is 400, not 401: the session itself is still valid.
    """
    limiter = request.app.state.login_limiter
    key = _login_key(request, user.email)
    limiter.check(key)
    if not verify_password(body.current_password, user.password_hash):
        limiter.record(key)
        audit("password_change_failed", user_id=user.id, ip=key[0])
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is wrong")
    if body.new_password == body.current_password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "New password must be different from the current one")
    user.password_hash = hash_password(body.new_password)
    db.commit()
    limiter.clear(key)
    audit("password_changed", user_id=user.id, ip=key[0])
    return _token_for(user, settings)


@router.get("/auth/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


def _active_admin_count(db) -> int:
    return db.scalar(
        select(func.count(User.id)).where(User.role == "admin", User.is_active.is_(True))
    ) or 0


@router.get("/admin/users", response_model=list[UserOut])
def list_users(response: Response, limit: int = Query(50, ge=1, le=200),
               offset: int = Query(0, ge=0), db=Depends(get_db),
               _admin: User = Depends(require_admin)):
    response.headers["X-Total-Count"] = str(
        db.scalar(select(func.count(User.id))) or 0
    )
    return db.scalars(
        select(User).order_by(User.id).limit(limit).offset(offset)
    ).all()


@router.patch("/admin/users/{user_id}/role", response_model=UserOut)
def change_role(user_id: int, body: RoleUpdateIn, db=Depends(get_db),
                admin: User = Depends(require_admin)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    if user.role == "admin" and body.role != "admin":
        if user.id == admin.id:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "You cannot demote yourself. Ask another admin to do it.",
            )
        if user.is_active and _active_admin_count(db) <= 1:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This is the only active admin; promote another admin first.",
            )
    old_role = user.role
    user.role = body.role
    db.commit()
    audit("role_changed", actor_id=admin.id, user_id=user.id, old=old_role, new=user.role)
    db.refresh(user)
    return user


@router.patch("/admin/users/{user_id}/active", response_model=UserOut)
def set_user_active(user_id: int, body: UserActiveIn, db=Depends(get_db),
                    admin: User = Depends(require_admin)):
    """Deactivate/reactivate a user. Deactivation blocks existing tokens too,
    because the role/active check reads the database on every request."""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    if not body.is_active and user.is_active:
        if user.id == admin.id:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "You cannot deactivate yourself."
            )
        if user.role == "admin" and _active_admin_count(db) <= 1:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This is the only active admin; promote another admin first.",
            )
    user.is_active = body.is_active
    db.commit()
    audit("user_active_changed", actor_id=admin.id, user_id=user.id, is_active=user.is_active)
    db.refresh(user)
    return user
