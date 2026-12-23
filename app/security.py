"""Password hashing (stdlib PBKDF2-HMAC-SHA256) and JWT bearer tokens."""
import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt

# OWASP-recommended work factor for PBKDF2-HMAC-SHA256. The iteration count
# is stored inside each hash, so hashes made with older counts still verify.
_ITERATIONS = 600_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return "pbkdf2_sha256${}${}${}".format(
        _ITERATIONS,
        base64.b64encode(salt).decode(),
        base64.b64encode(digest).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_b64, digest_b64 = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), base64.b64decode(salt_b64), int(iterations)
        )
        return hmac.compare_digest(digest, base64.b64decode(digest_b64))
    except Exception:
        return False


_DUMMY_HASH: str | None = None


def verify_dummy(password: str) -> None:
    """Spend the same hashing time as a real check.

    Login calls this when the email does not exist, so response timing does
    not reveal which emails are registered.
    """
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("dummy-password-for-timing-equalisation")
    verify_password(password, _DUMMY_HASH)


@dataclass(frozen=True)
class TokenClaims:
    user_id: int
    password_tag: str


def _password_tag(password_hash: str, secret: str) -> str:
    """Keyed fingerprint of the stored hash; reveals nothing about the password."""
    return hmac.new(secret.encode(), password_hash.encode(), hashlib.sha256).hexdigest()[:32]


def create_token(user_id: int, password_hash: str, secret: str, expire_minutes: int) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "iat": now, "exp": now + timedelta(minutes=expire_minutes),
               "pwt": _password_tag(password_hash, secret)}
    return jwt.encode(payload, secret, algorithm="HS256")


def decode_token(token: str, secret: str) -> TokenClaims | None:
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"], options={"require": ["exp", "sub"]})
        return TokenClaims(user_id=int(payload["sub"]), password_tag=str(payload["pwt"]))
    except Exception:
        return None


def token_matches_password(claims: TokenClaims, password_hash: str, secret: str) -> bool:
    """False once the password has changed, which revokes every older token."""
    return hmac.compare_digest(claims.password_tag.encode(),
                               _password_tag(password_hash, secret).encode())
