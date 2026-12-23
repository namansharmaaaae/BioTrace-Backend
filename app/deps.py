"""Shared FastAPI dependencies: DB session, current user, role guards."""
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .models import User
from .security import decode_token, token_matches_password
from .services.rate_limit import RateLimiter

_bearer = HTTPBearer(auto_error=False)


def get_db(request: Request):
    db = request.app.state.session_factory()
    try:
        yield db
    finally:
        db.close()


def get_settings_dep(request: Request):
    return request.app.state.settings


def get_ai_limiter(request: Request) -> RateLimiter:
    return request.app.state.ai_limiter


def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db=Depends(get_db),
) -> User:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login required")
    secret = request.app.state.settings.jwt_secret
    claims = decode_token(creds.credentials, secret)
    if claims is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")
    user = db.get(User, claims.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found or inactive")
    if not token_matches_password(claims, user.password_hash, secret):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            "Session ended because the password changed. Log in again.")
    return user


def require_role(*roles: str):
    def guard(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"This action needs role: {' or '.join(roles)} (you are {user.role})",
            )
        return user

    return guard


require_admin = require_role("admin")
require_reviewer = require_role("reviewer", "admin")
