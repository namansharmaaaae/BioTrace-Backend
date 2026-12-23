import base64
import os
import sys
import tempfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import make_url, select, text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Set BEFORE importing app.main: importing it builds an app, and tests must
# never touch the developer's real database/uploads or need a real secret.
os.environ["JWT_SECRET"] = "test-only-secret-that-is-at-least-32-chars"
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["UPLOAD_DIR"] = tempfile.mkdtemp(prefix="biotrace-test-uploads-")

from app.config import Settings  # noqa: E402
from app.database import make_engine  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import User  # noqa: E402

# A real 1x1 PNG (uploads are fully decoded + re-encoded now, so a header
# plus zero bytes is correctly rejected as a fake image).
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUqrBhwAaYsIoOWgk"
    "ArHIA5sBpxjUAAAAASUVORK5CYII="
)
FAKE_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


# Optional: run the same tests on PostgreSQL. The database is WIPED before every
# test, so its name must end in _test.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")


def _empty_postgres(url: str) -> str:
    if not (make_url(url).database or "").endswith("_test"):
        raise RuntimeError("TEST_DATABASE_URL must name a database ending in _test")
    engine = make_engine(url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    return url


@pytest.fixture()
def client(tmp_path):
    database_url = (_empty_postgres(TEST_DATABASE_URL) if TEST_DATABASE_URL
                    else f"sqlite:///{tmp_path}/test.db")
    settings = Settings(
        database_url=database_url,
        jwt_secret="test-only-secret-that-is-at-least-32-chars",
        upload_dir=str(tmp_path / "uploads"),
        max_upload_mb=5,
        ai_api_url="",  # mock mode
    )
    app = create_app(settings)
    with TestClient(app) as c:
        c.app_ref = app
        c.upload_dir = tmp_path / "uploads"
        yield c
    app.state.engine.dispose()


def register(client, email="student@example.com", name="Student", password="secret123"):
    r = client.post("/api/v1/auth/register",
                    json={"name": name, "email": email, "password": password})
    assert r.status_code == 201, r.text
    return r.json()


def login(client, email="student@example.com", password="secret123"):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def make_user(client, email, role):
    register(client, email=email, name=email.split("@")[0].title())
    db = client.app_ref.state.session_factory()
    user = db.scalar(select(User).where(User.email == email))
    user.role = role
    db.commit()
    db.close()
    return login(client, email=email)


def upload_observation(client, headers, **fields):
    data = {"organ": "leaf", "latitude": "26.843", "longitude": "75.565"}
    data.update(fields)
    return client.post(
        "/api/v1/observations", headers=headers, data=data,
        files={"file": ("tree.png", PNG_BYTES, "image/png")},
    )
