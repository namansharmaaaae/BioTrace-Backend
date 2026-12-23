"""Idempotent init: create tables, seed zones Z1–Z8, optional demo species.

Zones follow the team's work-division document (Z1–Z8). NOTE: the team's
ChatGPT chats also mention nine named zones + Main Gate — zones are rows, so
an admin can rename/add them via the API once the team settles this.
"""
from sqlalchemy import select

from .database import Base
from .models import Species, Zone

DEMO_SPECIES = [
    {
        "common_name": "Neem (DEMO)",
        "scientific_name": "Azadirachta indica",
        "family": "Meliaceae",
        "classification": "tree",
        "description": "DEMO DATA ONLY — sample record so the UI has something to show. "
                       "Replace with the team's real species dataset.",
        "is_native": True,
        "is_medicinal": True,
    },
    {
        "common_name": "Peepal (DEMO)",
        "scientific_name": "Ficus religiosa",
        "family": "Moraceae",
        "classification": "tree",
        "description": "DEMO DATA ONLY — sample record. No campus counts are claimed.",
        "is_native": True,
        "is_medicinal": True,
    },
]


def init_db(engine, session_factory, seed_demo: bool = False) -> None:
    Base.metadata.create_all(engine)
    db = session_factory()
    try:
        existing = {z.code for z in db.scalars(select(Zone)).all()}
        for i in range(1, 9):
            code = f"Z{i}"
            if code not in existing:
                db.add(Zone(code=code, name=f"Zone {i}", description=None))
        if seed_demo and db.scalars(select(Species)).first() is None:
            for item in DEMO_SPECIES:
                db.add(Species(**item))
        db.commit()
    finally:
        db.close()
