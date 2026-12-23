"""Pydantic request/response schemas — the contract Karan's frontend codes against."""
import re
from datetime import datetime, timezone
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _as_utc(v: datetime) -> datetime:
    # SQLite drops the timezone; without an offset, JavaScript reads the
    # timestamp as local time (5.5h off in India). PostgreSQL returns the
    # server's own timezone. Always emit UTC.
    return v.astimezone(timezone.utc) if v.tzinfo else v.replace(tzinfo=timezone.utc)


UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def valid_email(cls, v: str) -> str:
        v = v.strip().lower()
        if not EMAIL_RE.match(v):
            raise ValueError("invalid email address")
        return v


class LoginIn(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(max_length=128)

    @field_validator("email")
    @classmethod
    def norm_email(cls, v: str) -> str:
        return v.strip().lower()


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    email: str
    role: str
    is_active: bool
    created_at: UtcDatetime


class RoleUpdateIn(BaseModel):
    role: str

    @field_validator("role")
    @classmethod
    def valid_role(cls, v: str) -> str:
        if v not in ("student", "reviewer", "admin"):
            raise ValueError("role must be student, reviewer or admin")
        return v


class UserActiveIn(BaseModel):
    is_active: bool


class ZoneIn(BaseModel):
    code: str = Field(min_length=1, max_length=10)
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class ZoneUpdate(BaseModel):
    """PATCH body: only fields actually sent are changed."""

    code: str | None = Field(default=None, min_length=1, max_length=10)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class ZoneOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    name: str
    description: str | None = None
    tree_count: int = 0
    species_count: int = 0


class SpeciesIn(BaseModel):
    common_name: str = Field(min_length=1, max_length=160)
    scientific_name: str | None = Field(default=None, max_length=200)
    family: str | None = Field(default=None, max_length=120)
    classification: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=5000)
    botanical_characteristics: str | None = Field(default=None, max_length=5000)
    medicinal_uses: str | None = Field(default=None, max_length=5000)
    ecological_benefits: str | None = Field(default=None, max_length=5000)
    origin: str | None = Field(default=None, max_length=160)
    is_native: bool = False
    is_medicinal: bool = False
    image_url: str | None = Field(default=None, max_length=500)
    conservation_status: str | None = Field(default=None, max_length=80)
    approximate_height: str | None = Field(default=None, max_length=80)


class SpeciesUpdate(BaseModel):
    """PATCH body: only fields actually sent are changed (true partial update)."""

    common_name: str | None = Field(default=None, min_length=1, max_length=160)
    scientific_name: str | None = Field(default=None, max_length=200)
    family: str | None = Field(default=None, max_length=120)
    classification: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=5000)
    botanical_characteristics: str | None = Field(default=None, max_length=5000)
    medicinal_uses: str | None = Field(default=None, max_length=5000)
    ecological_benefits: str | None = Field(default=None, max_length=5000)
    origin: str | None = Field(default=None, max_length=160)
    is_native: bool | None = None
    is_medicinal: bool | None = None
    image_url: str | None = Field(default=None, max_length=500)
    conservation_status: str | None = Field(default=None, max_length=80)
    approximate_height: str | None = Field(default=None, max_length=80)


class SpeciesOut(BaseModel):
    id: int
    common_name: str
    scientific_name: str | None = None
    family: str | None = None
    classification: str | None = None
    description: str | None = None
    botanical_characteristics: str | None = None
    medicinal_uses: str | None = None
    ecological_benefits: str | None = None
    origin: str | None = None
    is_native: bool = False
    is_medicinal: bool = False
    image_url: str | None = None
    conservation_status: str | None = None
    approximate_height: str | None = None
    tree_count: int = 0  # verified trees of this species currently recorded
    zones: list[str] = []  # zone codes where verified trees of it exist


class ImportRowOut(BaseModel):
    line: int  # line number in the CSV file
    message: str


class SpeciesImportOut(BaseModel):
    """Nothing is saved when `errors` is non-empty or `dry_run` is true."""
    dry_run: bool
    saved: bool
    new_species: int
    skipped: list[ImportRowOut]
    errors: list[ImportRowOut]


class TreeOut(BaseModel):
    id: int
    species_id: int | None = None
    species_common_name: str | None = None
    species_scientific_name: str | None = None
    zone_id: int | None = None
    zone_code: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    status: str
    source_observation_id: int | None = None
    image_url: str | None = None  # relative to API host, e.g. /uploads/<file>
    verified_at: UtcDatetime | None = None
    created_at: UtcDatetime


class NearbyTreeOut(TreeOut):
    """An already-verified tree close to an observation: a possible duplicate."""
    distance_m: float
    same_species: bool  # matches the AI prediction; false when there is none


class TreeUpdate(BaseModel):
    """Admin correction of a verified tree (bad approvals are not permanent)."""

    species_id: int | None = None
    zone_id: int | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    status: str | None = None

    @field_validator("status")
    @classmethod
    def valid_status(cls, v: str | None) -> str | None:
        if v is not None and v not in ("verified", "removed"):
            raise ValueError("status must be verified or removed")
        return v


class IdentifyOut(BaseModel):
    species_name: str | None = None
    scientific_name: str | None = None
    confidence: float | None = None  # 0.0-1.0
    ai_mode: str  # live | mock | error
    message: str | None = None
    raw: dict | None = None


class ObservationOut(BaseModel):
    id: int
    user_id: int
    image_url: str  # relative to API host: prepend the backend origin
    zone_id: int | None = None
    zone_code: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    notes: str | None = None
    organ: str
    predicted_species_name: str | None = None
    predicted_scientific_name: str | None = None
    ai_confidence: float | None = None
    ai_mode: str
    status: str
    reviewer_id: int | None = None
    review_note: str | None = None
    reviewed_at: UtcDatetime | None = None
    # Final verified identity after review (null until approved/corrected).
    verified_species_name: str | None = None
    verified_scientific_name: str | None = None
    tree_id: int | None = None
    warnings: list[str] = []
    created_at: UtcDatetime


class ReviewIn(BaseModel):
    note: str | None = Field(default=None, max_length=2000)
    # Link to an already-recorded tree instead of creating a new one
    # (ten photos of one tree should not become ten trees).
    existing_tree_id: int | None = None


class CorrectIn(BaseModel):
    corrected_species_name: str = Field(min_length=1, max_length=200)
    corrected_scientific_name: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=2000)
    existing_tree_id: int | None = None


class VerificationRecordOut(BaseModel):
    id: int
    observation_id: int
    reviewer_id: int
    action: str
    corrected_species_name: str | None = None
    corrected_scientific_name: str | None = None
    approved_species_id: int | None = None
    approved_species_name: str | None = None
    approved_scientific_name: str | None = None
    note: str | None = None
    created_at: UtcDatetime


class StatsOut(BaseModel):
    total_trees: int
    total_species: int
    total_zones: int
    total_observations: int
    observations_by_status: dict
    ai_mode: str  # live if AI_API_URL is configured, else mock
