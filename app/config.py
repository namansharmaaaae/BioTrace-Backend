"""Application settings, read from environment variables (see .env.example)."""
import os
from dataclasses import dataclass, field

_PLACEHOLDER_SECRETS = {
    "",
    "dev-only-change-me",
    "change-me-to-a-long-random-string",
    "replace-with-a-long-random-secret",
    "test-secret",
}


def _load_dotenv(path: str = ".env") -> None:
    """Tiny .env loader so we need no extra dependency. Real env vars win."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def require_jwt_secret(secret: str | None) -> str:
    """Refuse to run with a missing/public/short JWT secret.

    A known secret lets anyone forge an admin token, so there is no safe
    default. Generate one and put it in .env (see README quick start).
    """
    secret = (secret or "").strip()
    if secret in _PLACEHOLDER_SECRETS or len(secret) < 32:
        raise RuntimeError(
            "JWT_SECRET is missing, a placeholder, or under 32 characters. "
            "Generate one with:  py -c \"import secrets; print(secrets.token_urlsafe(48))\"  "
            "and put it in .env as JWT_SECRET=<that value> (see README)."
        )
    return secret


@dataclass
class Settings:
    database_url: str = "sqlite:///./biotrace.db"
    jwt_secret: str = ""
    jwt_expire_minutes: int = 720  # 12h; no revocation list, so keep it bounded
    cors_origins: list = field(default_factory=lambda: ["http://localhost:5173"])
    upload_dir: str = "uploads"
    max_upload_mb: int = 5
    ai_api_url: str = ""
    ai_api_key: str = ""
    ai_api_timeout: float = 20.0
    seed_demo_data: bool = False
    login_rate_limit: int = 10        # failed logins allowed per window
    login_rate_window_seconds: int = 300
    ai_rate_limit: int = 60           # uploads/identifications per user per window
    ai_rate_window_seconds: int = 3600

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_body_bytes(self) -> int:
        """Whole request: the file plus room for the other form fields."""
        return self.max_upload_bytes + 1024 * 1024


def get_settings() -> Settings:
    _load_dotenv()
    origins = os.getenv("CORS_ORIGINS", "http://localhost:5173")
    return Settings(
        database_url=os.getenv("DATABASE_URL", "sqlite:///./biotrace.db"),
        jwt_secret=require_jwt_secret(os.getenv("JWT_SECRET", "")),
        jwt_expire_minutes=int(os.getenv("JWT_EXPIRE_MINUTES", "720")),
        cors_origins=[o.strip() for o in origins.split(",") if o.strip()],
        upload_dir=os.getenv("UPLOAD_DIR", "uploads"),
        max_upload_mb=int(os.getenv("MAX_UPLOAD_MB", "5")),
        ai_api_url=os.getenv("AI_API_URL", "").strip(),
        ai_api_key=os.getenv("AI_API_KEY", "").strip(),
        ai_api_timeout=float(os.getenv("AI_API_TIMEOUT", "20")),
        seed_demo_data=os.getenv("SEED_DEMO_DATA", "false").lower() in ("1", "true", "yes"),
        login_rate_limit=int(os.getenv("LOGIN_RATE_LIMIT", "10")),
        login_rate_window_seconds=int(os.getenv("LOGIN_RATE_WINDOW_SECONDS", "300")),
        ai_rate_limit=int(os.getenv("AI_RATE_LIMIT", "60")),
        ai_rate_window_seconds=int(os.getenv("AI_RATE_WINDOW_SECONDS", "3600")),
    )
