"""Identify (no save) + observation submission/management + verification.

Workflow: upload -> backend stores image -> AI API identifies (or mock/error)
-> observation saved as 'pending' -> reviewer approves/rejects/corrects
-> approval creates (or links) a verified Tree for the GIS map.

AI calls run in a threadpool so a slow AI API never freezes the whole API.
"""
import os

from fastapi import (
    APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status,
)
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import selectinload

from ..deps import (
    get_ai_limiter, get_current_user, get_db, get_settings_dep, require_reviewer,
)
from ..models import (
    ORGANS, Observation, Species, Tree, User, VerificationRecord, Zone, utcnow,
)
from ..observability import audit
from ..schemas import (
    CorrectIn, IdentifyOut, NearbyTreeOut, ObservationOut, ReviewIn, VerificationRecordOut,
)
from ..serializers import observation_out, tree_out, verification_record_out
from ..services.ai_client import identify_image
from ..services.geo import bounding_box, distance_m
from ..services.uploads import delete_image, read_and_validate_image, save_image

router = APIRouter(tags=["observations"])

Limit = Query(50, ge=1, le=200)
Offset = Query(0, ge=0)


def _check_organ(organ: str) -> str:
    organ = organ.lower()
    if organ not in ORGANS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"organ must be one of: {', '.join(ORGANS)}")
    return organ


def _check_coords(latitude, longitude):
    if (latitude is None) != (longitude is None):
        raise HTTPException(
            422,
            "latitude and longitude must be sent together",
        )
    if latitude is not None and not -90 <= latitude <= 90:
        raise HTTPException(
            422, "latitude must be between -90 and 90"
        )
    if longitude is not None and not -180 <= longitude <= 180:
        raise HTTPException(
            422,
            "longitude must be between -180 and 180",
        )


@router.post("/identify", response_model=IdentifyOut)
async def identify(file: UploadFile = File(...), organ: str = Form("leaf"),
                   user: User = Depends(get_current_user),
                   db=Depends(get_db),
                   settings=Depends(get_settings_dep),
                   limiter=Depends(get_ai_limiter)):
    """Identify a photo WITHOUT saving anything (frontend preview step).

    Frontend flow note: preview-then-submit calls the AI twice (double quota,
    possibly different answers). Prefer submitting the observation directly
    and showing its AI result; use /identify only for a true preview.
    """
    organ = _check_organ(organ)
    limiter.hit(user.id)
    data, _ext = await read_and_validate_image(file, settings.max_upload_bytes)
    db.commit()  # hand the DB connection back before the slow AI call
    result = await run_in_threadpool(
        identify_image, settings, data, file.filename or "image.jpg",
        file.content_type or "", organ,
    )
    return IdentifyOut(**result)


@router.post("/observations", response_model=ObservationOut, status_code=status.HTTP_201_CREATED)
async def create_observation(
    file: UploadFile = File(...),
    organ: str = Form("leaf"),
    zone_id: int | None = Form(None),
    latitude: float | None = Form(None),
    longitude: float | None = Form(None),
    notes: str | None = Form(None, max_length=2000),
    user: User = Depends(get_current_user),
    db=Depends(get_db),
    settings=Depends(get_settings_dep),
    limiter=Depends(get_ai_limiter),
):
    organ = _check_organ(organ)
    _check_coords(latitude, longitude)
    if zone_id is not None and db.get(Zone, zone_id) is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "zone_id does not exist")
    limiter.hit(user.id)
    data, ext = await read_and_validate_image(file, settings.max_upload_bytes)
    db.commit()  # hand the DB connection back before the slow AI call
    ai = await run_in_threadpool(
        identify_image, settings, data, file.filename or f"image{ext}",
        file.content_type or "", organ,
    )
    filename = save_image(settings.upload_dir, data, ext)
    obs = Observation(
        user_id=user.id, image_path=filename, zone_id=zone_id,
        latitude=latitude, longitude=longitude, notes=notes, organ=organ,
        predicted_species_name=ai["species_name"],
        predicted_scientific_name=ai["scientific_name"],
        ai_confidence=ai["confidence"], ai_raw=ai["raw"], ai_mode=ai["ai_mode"],
        status="pending",
    )
    db.add(obs)
    try:
        db.commit()
    except Exception:
        db.rollback()
        delete_image(settings.upload_dir, filename)  # no orphaned uploads
        raise
    db.refresh(obs)
    return observation_out(obs)


@router.get("/observations/mine", response_model=list[ObservationOut])
def my_observations(response: Response, limit: int = Limit, offset: int = Offset,
                    user: User = Depends(get_current_user), db=Depends(get_db)):
    response.headers["X-Total-Count"] = str(db.scalar(
        select(func.count(Observation.id)).where(Observation.user_id == user.id)
    ) or 0)
    rows = db.scalars(
        select(Observation).where(Observation.user_id == user.id)
        .options(selectinload(Observation.zone), selectinload(Observation.verified_tree),
                 selectinload(Observation.tree))
        .order_by(Observation.created_at.desc(), Observation.id.desc())
        .limit(limit).offset(offset)
    ).all()
    return [observation_out(o) for o in rows]


def _get_observation_or_404(db, observation_id: int) -> Observation:
    obs = db.get(Observation, observation_id)
    if obs is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Observation not found")
    return obs


@router.get("/observations/{observation_id}", response_model=ObservationOut)
def get_observation(observation_id: int, user: User = Depends(get_current_user),
                    db=Depends(get_db)):
    obs = _get_observation_or_404(db, observation_id)
    if obs.user_id != user.id and user.role not in ("reviewer", "admin"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your observation")
    return observation_out(obs)


@router.delete("/observations/{observation_id}", status_code=status.HTTP_204_NO_CONTENT)
def withdraw_observation(observation_id: int, user: User = Depends(get_current_user),
                         db=Depends(get_db), settings=Depends(get_settings_dep)):
    """Withdraw (delete) your own still-pending observation and its photo."""
    obs = _get_observation_or_404(db, observation_id)
    if obs.user_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your observation")
    if obs.status != "pending":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Only pending observations can be withdrawn (this one is {obs.status})",
        )
    filename = obs.image_path
    # Conditional: a reviewer may have approved it since we read it.
    deleted = db.execute(delete(Observation).where(
        Observation.id == observation_id, Observation.status == "pending")).rowcount
    db.commit()
    if deleted == 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "Observation was reviewed in the meantime")
    delete_image(settings.upload_dir, filename)


@router.post("/observations/{observation_id}/retry-ai", response_model=ObservationOut)
async def retry_ai(observation_id: int, user: User = Depends(get_current_user),
                   db=Depends(get_db), settings=Depends(get_settings_dep),
                   limiter=Depends(get_ai_limiter)):
    """Retry AI identification after ai_mode error/mock. Stays pending."""
    obs = _get_observation_or_404(db, observation_id)
    if obs.user_id != user.id and user.role not in ("reviewer", "admin"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your observation")
    if obs.status != "pending":
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Only pending observations can be re-identified"
        )
    if obs.ai_mode == "live":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This observation already has a live AI result",
        )
    limiter.hit(user.id)
    path = os.path.join(settings.upload_dir, os.path.basename(obs.image_path))
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Stored image is missing; upload again"
        ) from None
    ext = os.path.splitext(obs.image_path)[1]
    content_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                    ".png": "image/png", ".webp": "image/webp"}.get(ext, "")
    db.commit()  # release connection before the slow AI call
    ai = await run_in_threadpool(
        identify_image, settings, data, obs.image_path, content_type, obs.organ
    )
    # Conditional: a reviewer may have decided while the AI call was running, and
    # a reviewed observation must keep the prediction the reviewer saw.
    updated = db.execute(
        update(Observation)
        .where(Observation.id == observation_id, Observation.status == "pending")
        .values(predicted_species_name=ai["species_name"],
                predicted_scientific_name=ai["scientific_name"],
                ai_confidence=ai["confidence"], ai_raw=ai["raw"], ai_mode=ai["ai_mode"])
    ).rowcount
    db.commit()
    if updated == 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "Observation was reviewed in the meantime")
    db.refresh(obs)
    return observation_out(obs)


# ---- Verification (reviewer + admin) --------------------------------------
@router.get("/verification/queue", response_model=list[ObservationOut])
def verification_queue(response: Response, limit: int = Limit, offset: int = Offset,
                       db=Depends(get_db), _reviewer: User = Depends(require_reviewer)):
    response.headers["X-Total-Count"] = str(db.scalar(
        select(func.count(Observation.id)).where(Observation.status == "pending")
    ) or 0)
    rows = db.scalars(
        select(Observation).where(Observation.status == "pending")
        .options(selectinload(Observation.zone))
        .order_by(Observation.created_at.asc(), Observation.id.asc())
        .limit(limit).offset(offset)
    ).all()
    return [observation_out(o) for o in rows]


@router.get("/verification/reviewed", response_model=list[ObservationOut])
def reviewed_observations(
    response: Response,
    review_status: str = Query("approved", alias="status",
                               pattern="^(approved|rejected|corrected)$"),
    limit: int = Limit, offset: int = Offset,
    db=Depends(get_db), _reviewer: User = Depends(require_reviewer),
):
    """Already-reviewed observations, newest review first (Member 5)."""
    response.headers["X-Total-Count"] = str(db.scalar(
        select(func.count(Observation.id)).where(Observation.status == review_status)
    ) or 0)
    rows = db.scalars(
        select(Observation).where(Observation.status == review_status)
        .options(selectinload(Observation.zone), selectinload(Observation.verified_tree),
                 selectinload(Observation.tree))
        .order_by(Observation.reviewed_at.desc(), Observation.id.desc())
        .limit(limit).offset(offset)
    ).all()
    return [observation_out(o) for o in rows]


@router.get("/verification/{observation_id}/history",
            response_model=list[VerificationRecordOut])
def verification_history(observation_id: int, user: User = Depends(get_current_user),
                         db=Depends(get_db)):
    """Audit trail for one observation (owner, reviewer or admin)."""
    obs = _get_observation_or_404(db, observation_id)
    if obs.user_id != user.id and user.role not in ("reviewer", "admin"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your observation")
    rows = db.scalars(
        select(VerificationRecord)
        .where(VerificationRecord.observation_id == observation_id)
        .options(selectinload(VerificationRecord.approved_species))
        .order_by(VerificationRecord.created_at.asc(), VerificationRecord.id.asc())
    ).all()
    return [verification_record_out(r) for r in rows]


def _same_species(species: Species | None, common_name, scientific_name) -> bool:
    """Scientific names decide when both sides have one; otherwise common names."""
    if species is None:
        return False
    if scientific_name and species.scientific_name:
        return species.scientific_name.lower() == scientific_name.strip().lower()
    return bool(common_name) and species.common_name.lower() == common_name.strip().lower()


@router.get("/verification/{observation_id}/nearby-trees", response_model=list[NearbyTreeOut])
def nearby_trees(
    observation_id: int,
    radius_m: float = Query(25, ge=1, le=500, description="Phone GPS is often 5-20 m off"),
    db=Depends(get_db), _reviewer: User = Depends(require_reviewer),
):
    """Verified trees close to this observation, nearest first (max 20).

    Show these before approving: if one is the same physical tree, approve or
    correct with its id as existing_tree_id. Empty list if the observation has
    no coordinates. This only suggests; the reviewer decides.
    """
    obs = _get_observation_or_404(db, observation_id)
    if obs.latitude is None or obs.longitude is None:
        return []
    min_lat, max_lat, min_lon, max_lon = bounding_box(obs.latitude, obs.longitude, radius_m)
    candidates = db.scalars(
        select(Tree)
        .options(selectinload(Tree.species), selectinload(Tree.zone),
                 selectinload(Tree.source_observation))
        .where(Tree.status == "verified", Tree.latitude.between(min_lat, max_lat),
               Tree.longitude.between(min_lon, max_lon))
    ).all()
    nearby = []
    for tree in candidates:
        distance = distance_m(obs.latitude, obs.longitude, tree.latitude, tree.longitude)
        if distance <= radius_m:
            nearby.append(NearbyTreeOut(
                **tree_out(tree).model_dump(), distance_m=round(distance, 1),
                same_species=_same_species(tree.species, obs.predicted_species_name,
                                           obs.predicted_scientific_name)))
    nearby.sort(key=lambda t: (t.distance_m, t.id))
    return nearby[:20]


def _claim_pending(db, observation_id: int, reviewer: User, new_status: str,
                   note) -> Observation:
    """Atomically move pending -> new_status so two reviewers cannot both win."""
    obs = _get_observation_or_404(db, observation_id)
    if obs.user_id == reviewer.id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "You cannot review your own observation"
        )
    claimed = db.execute(
        update(Observation)
        .where(Observation.id == observation_id, Observation.status == "pending")
        .values(status=new_status, reviewer_id=reviewer.id, review_note=note,
                reviewed_at=utcnow())
    ).rowcount
    if claimed == 0:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Observation has already been reviewed; only pending ones can be reviewed",
        )
    db.expire(obs)
    return obs


def _find_or_create_species(db, common_name, scientific_name) -> Species:
    """Scientific name is the identity; common names are ambiguous ("Ashoka").

    Exact case-insensitive matching only — no LIKE, so "%" matches nothing.
    """
    common_name = (common_name or "").strip() or None
    scientific_name = (scientific_name or "").strip() or None
    if scientific_name:
        matches = db.scalars(select(Species).where(
            func.lower(Species.scientific_name) == scientific_name.lower()
        )).all()
    elif common_name:
        matches = db.scalars(select(Species).where(
            func.lower(Species.common_name) == common_name.lower()
        )).all()
        if len(matches) > 1:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Several species share this common name; send the scientific name",
            )
    else:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "No species to approve (AI gave no identification); "
            "use /correct to supply one",
        )
    if matches:
        return matches[0]
    species = Species(
        common_name=(common_name or scientific_name)[:160],
        scientific_name=scientific_name,
        classification="tree",
    )
    db.add(species)
    db.flush()
    return species


def _verify(db, observation_id: int, reviewer: User, action: str,
            species_name, scientific_name, note, existing_tree_id) -> Observation:
    existing_tree = None
    if existing_tree_id is not None:
        existing_tree = db.get(Tree, existing_tree_id)
        if existing_tree is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "existing_tree_id does not exist"
            )
        if existing_tree.status != "verified":
            raise HTTPException(
                status.HTTP_409_CONFLICT, "That tree was removed; link to a verified tree"
            )
    new_status = "corrected" if action == "correct" else "approved"
    obs = _claim_pending(db, observation_id, reviewer, new_status, note)
    try:
        if action == "approve":
            species_name = obs.predicted_species_name
            scientific_name = obs.predicted_scientific_name
        if existing_tree is not None:
            # Link to the already-recorded tree; create nothing new.
            tree = existing_tree
            species = tree.species
            if (species_name or scientific_name) and not _same_species(
                    species, species_name, scientific_name):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"Tree {tree.id} is recorded as a different species. Use /correct with "
                    "that tree's species, or leave out existing_tree_id.",
                )
        else:
            species = _find_or_create_species(db, species_name, scientific_name)
            tree = Tree(
                species_id=species.id, zone_id=obs.zone_id,
                latitude=obs.latitude, longitude=obs.longitude, status="verified",
                source_observation_id=obs.id,
            )
            db.add(tree)
            db.flush()
        obs.verified_tree_id = tree.id
        db.add(VerificationRecord(
            observation_id=obs.id, reviewer_id=reviewer.id, action=action,
            corrected_species_name=species_name if action == "correct" else None,
            corrected_scientific_name=scientific_name if action == "correct" else None,
            approved_species_id=species.id if species else None,
            note=note,
        ))
        db.commit()
    except Exception:
        # Species-resolution 409s etc. must roll the claim back to pending.
        db.rollback()
        raise
    db.refresh(obs)
    audit("observation_reviewed", actor_id=reviewer.id, observation_id=obs.id, action=action,
          tree_id=obs.verified_tree_id)
    return obs


@router.post("/verification/{observation_id}/approve", response_model=ObservationOut)
def approve(observation_id: int, body: ReviewIn | None = None, db=Depends(get_db),
            reviewer: User = Depends(require_reviewer)):
    obs = _verify(db, observation_id, reviewer, "approve", None, None,
                  body.note if body else None,
                  body.existing_tree_id if body else None)
    return observation_out(obs)


@router.post("/verification/{observation_id}/reject", response_model=ObservationOut)
def reject(observation_id: int, body: ReviewIn | None = None, db=Depends(get_db),
           reviewer: User = Depends(require_reviewer)):
    note = body.note if body else None
    obs = _claim_pending(db, observation_id, reviewer, "rejected", note)
    db.add(VerificationRecord(observation_id=obs.id, reviewer_id=reviewer.id,
                              action="reject", note=note))
    db.commit()
    audit("observation_reviewed", actor_id=reviewer.id, observation_id=obs.id, action="reject")
    db.refresh(obs)
    return observation_out(obs)


@router.post("/verification/{observation_id}/correct", response_model=ObservationOut)
def correct(observation_id: int, body: CorrectIn, db=Depends(get_db),
            reviewer: User = Depends(require_reviewer)):
    """Reviewer fixes the AI result; observation is approved as 'corrected'."""
    obs = _verify(db, observation_id, reviewer, "correct",
                  body.corrected_species_name, body.corrected_scientific_name,
                  body.note, body.existing_tree_id)
    return observation_out(obs)
