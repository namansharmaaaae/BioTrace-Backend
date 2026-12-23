"""Create the first admin (or a reviewer) account. No hard-coded credentials.

Usage (from the project folder):
    py scripts/create_admin.py --name "Naman Sharma" --email you@example.com --role admin
It asks for the password without echoing it. Uses DATABASE_URL from the env/.env.
(This script only touches the database, so it does not need JWT_SECRET.)
"""
import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select  # noqa: E402

from app.config import _load_dotenv  # noqa: E402
from app.database import make_engine, make_session_factory  # noqa: E402
from app.models import User  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.seed import init_db  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--role", choices=["admin", "reviewer", "student"], default="admin")
    args = parser.parse_args()

    password = getpass.getpass("Password (min 8 chars): ")
    if len(password) < 8:
        raise SystemExit("Password too short (minimum 8 characters)")
    if password != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match")

    _load_dotenv()
    database_url = os.getenv("DATABASE_URL", "sqlite:///./biotrace.db")
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    init_db(engine, factory)
    db = factory()
    email = args.email.strip().lower()
    existing = db.scalar(select(User).where(User.email == email))
    if existing:
        existing.role = args.role
        existing.password_hash = hash_password(password)
        existing.is_active = True
        db.commit()
        print(f"Updated {email} -> role {args.role}")
    else:
        db.add(User(name=args.name, email=email,
                    password_hash=hash_password(password), role=args.role))
        db.commit()
        print(f"Created {args.role} account for {email}")
    db.close()


if __name__ == "__main__":
    main()
