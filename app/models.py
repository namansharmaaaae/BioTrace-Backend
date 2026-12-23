"""Database models.

Member 4 owns the PostgreSQL design — these models are deliberately plain
SQLAlchemy so they run unchanged on SQLite (local dev) and PostgreSQL.
Zones are data (rows), not hard-coded enums, so the team can rename/add zones
without a code change.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, Float, ForeignKey, Integer, JSON, String, Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base

ROLES = ("student", "reviewer", "admin")
OBSERVATION_STATUSES = ("pending", "approved", "rejected", "corrected", "withdrawn")
TREE_STATUSES = ("verified", "removed")
VERIFICATION_ACTIONS = ("approve", "reject", "correct")
AI_MODES = ("live", "mock", "error")
ORGANS = ("leaf", "flower", "fruit", "bark", "whole")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _check(column: str, values: tuple, name: str) -> CheckConstraint:
    allowed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=name)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (_check("role", ROLES, "ck_users_role"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="student")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Zone(Base):
    __tablename__ = "zones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(10), unique=True, index=True)  # e.g. Z1
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    trees = relationship("Tree", back_populates="zone")


class Species(Base):
    __tablename__ = "species"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    common_name: Mapped[str] = mapped_column(String(160), index=True)
    # Unique (NULLs allowed): scientific name is the species identity.
    scientific_name: Mapped[str | None] = mapped_column(
        String(200), nullable=True, unique=True, index=True
    )
    family: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    classification: Mapped[str | None] = mapped_column(String(80), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    botanical_characteristics: Mapped[str | None] = mapped_column(Text, nullable=True)
    medicinal_uses: Mapped[str | None] = mapped_column(Text, nullable=True)
    ecological_benefits: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin: Mapped[str | None] = mapped_column(String(160), nullable=True)
    is_native: Mapped[bool] = mapped_column(Boolean, default=False)
    is_medicinal: Mapped[bool] = mapped_column(Boolean, default=False)
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    conservation_status: Mapped[str | None] = mapped_column(String(80), nullable=True)
    approximate_height: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    trees = relationship("Tree", back_populates="species")


class Observation(Base):
    """A user-submitted tree photo + AI result, awaiting human verification."""

    __tablename__ = "observations"
    __table_args__ = (
        _check("status", OBSERVATION_STATUSES, "ck_observations_status"),
        _check("ai_mode", AI_MODES, "ck_observations_ai_mode"),
        _check("organ", ORGANS, "ck_observations_organ"),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL)", name="ck_observations_coords_pair"
        ),
        CheckConstraint(
            "latitude IS NULL OR (latitude >= -90 AND latitude <= 90)",
            name="ck_observations_latitude",
        ),
        CheckConstraint(
            "longitude IS NULL OR (longitude >= -180 AND longitude <= 180)",
            name="ck_observations_longitude",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    image_path: Mapped[str] = mapped_column(String(500))  # filename under UPLOAD_DIR
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    organ: Mapped[str] = mapped_column(String(20), default="leaf")
    predicted_species_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    predicted_scientific_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    ai_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0.0-1.0
    ai_raw: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ai_mode: Mapped[str] = mapped_column(String(20), default="mock")
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Tree this observation was verified as (newly created or linked existing).
    verified_tree_id: Mapped[int | None] = mapped_column(
        ForeignKey("trees.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user = relationship("User", foreign_keys=[user_id])
    zone = relationship("Zone")
    reviewer = relationship("User", foreign_keys=[reviewer_id])
    verified_tree = relationship("Tree", foreign_keys=[verified_tree_id])
    # Tree created from this observation (at most one; unique FK on Tree).
    tree = relationship(
        "Tree", back_populates="source_observation", uselist=False,
        foreign_keys="Tree.source_observation_id",
    )


class Tree(Base):
    """A verified tree record — what Member 4's GIS map displays."""

    __tablename__ = "trees"
    __table_args__ = (
        _check("status", TREE_STATUSES, "ck_trees_status"),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL)", name="ck_trees_coords_pair"
        ),
        CheckConstraint(
            "latitude IS NULL OR (latitude >= -90 AND latitude <= 90)",
            name="ck_trees_latitude",
        ),
        CheckConstraint(
            "longitude IS NULL OR (longitude >= -180 AND longitude <= 180)",
            name="ck_trees_longitude",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    species_id: Mapped[int | None] = mapped_column(ForeignKey("species.id"), nullable=True)
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="verified", index=True)
    # Unique: one observation can create at most one tree (double-approval guard).
    source_observation_id: Mapped[int | None] = mapped_column(
        ForeignKey("observations.id"), nullable=True, unique=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    species = relationship("Species", back_populates="trees")
    zone = relationship("Zone", back_populates="trees")
    source_observation = relationship(
        "Observation", back_populates="tree", foreign_keys=[source_observation_id]
    )


class VerificationRecord(Base):
    """Audit trail of every reviewer action (Member 5 maintains these)."""

    __tablename__ = "verification_records"
    __table_args__ = (_check("action", VERIFICATION_ACTIONS, "ck_verification_action"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    observation_id: Mapped[int] = mapped_column(ForeignKey("observations.id"), index=True)
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(20))  # approve|reject|correct
    corrected_species_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    corrected_scientific_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    approved_species_id: Mapped[int | None] = mapped_column(
        ForeignKey("species.id"), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    observation = relationship("Observation", foreign_keys=[observation_id])
    reviewer = relationship("User")
    approved_species = relationship("Species")
