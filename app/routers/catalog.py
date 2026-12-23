"""Public catalog: species, zones, verified trees / GIS map, dashboard stats.

List endpoints accept ?limit=&offset= and return the total in the
X-Total-Count header (the body stays a plain JSON list for the frontend).
"""
from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from ..deps import get_db, get_settings_dep, require_admin
from ..models import Observation, Species, Tree, User, Zone
from ..observability import audit
from ..schemas import (
    ImportRowOut, SpeciesImportOut, SpeciesIn, SpeciesOut, SpeciesUpdate, StatsOut, TreeOut, TreeUpdate,
    ZoneIn, ZoneOut, ZoneUpdate,
)
from ..serializers import species_aggregates, species_out, tree_out, zone_counts, zone_out
from ..services.species_import import CsvFormatError, parse_species_csv

router = APIRouter(tags=["catalog"])

Limit = Query(50, ge=1, le=200)
Offset = Query(0, ge=0)


def _page(response: Response, total: int) -> None:
    response.headers["X-Total-Count"] = str(total)


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---- Species -------------------------------------------------------------
@router.get("/species", response_model=list[SpeciesOut])
def list_species(
    response: Response,
    q: str | None = Query(None, description="Search common/scientific name or family"),
    family: str | None = None,
    is_native: bool | None = None,
    is_medicinal: bool | None = None,
    zone_code: str | None = Query(None, description="Only species with verified trees in this zone, e.g. Z1"),
    sort: str = Query("name", pattern="^(name|count)$"),
    limit: int = Limit,
    offset: int = Offset,
    db=Depends(get_db),
):
    stmt = select(Species)
    if q:
        like = f"%{_escape_like(q)}%"
        stmt = stmt.where(or_(
            Species.common_name.ilike(like, escape="\\"),
            Species.scientific_name.ilike(like, escape="\\"),
            Species.family.ilike(like, escape="\\"),
        ))
    if family:
        stmt = stmt.where(func.lower(Species.family) == family.strip().lower())
    if is_native is not None:
        stmt = stmt.where(Species.is_native == is_native)
    if is_medicinal is not None:
        stmt = stmt.where(Species.is_medicinal == is_medicinal)
    if zone_code:
        stmt = (stmt.join(Tree, Tree.species_id == Species.id)
                .join(Zone, Zone.id == Tree.zone_id)
                .where(Zone.code == zone_code.upper(), Tree.status == "verified")
                .distinct())
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    _page(response, total)

    if sort == "count":
        tree_counts = (
            select(Tree.species_id, func.count(Tree.id).label("n"))
            .where(Tree.status == "verified")
            .group_by(Tree.species_id)
            .subquery()
        )
        stmt = stmt.outerjoin(tree_counts, tree_counts.c.species_id == Species.id).order_by(
            func.coalesce(tree_counts.c.n, 0).desc(), func.lower(Species.common_name)
        )
    else:
        stmt = stmt.order_by(func.lower(Species.common_name))
    rows = db.scalars(stmt.limit(limit).offset(offset)).all()
    aggregates = species_aggregates(db, [s.id for s in rows])
    return [species_out(db, s, aggregates) for s in rows]


@router.get("/species/{species_id}", response_model=SpeciesOut)
def get_species(species_id: int, db=Depends(get_db)):
    species = db.get(Species, species_id)
    if species is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Species not found")
    return species_out(db, species)


def _check_scientific_name_free(db, scientific_name, exclude_id=None) -> None:
    if not scientific_name:
        return
    stmt = select(Species.id).where(
        func.lower(Species.scientific_name) == scientific_name.strip().lower()
    )
    if exclude_id is not None:
        stmt = stmt.where(Species.id != exclude_id)
    if db.scalar(stmt) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A species with this scientific name already exists",
        )


@router.post("/species", response_model=SpeciesOut, status_code=status.HTTP_201_CREATED)
def create_species(body: SpeciesIn, db=Depends(get_db), _admin: User = Depends(require_admin)):
    _check_scientific_name_free(db, body.scientific_name)
    species = Species(**body.model_dump())
    db.add(species)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A species with this scientific name already exists",
        ) from None
    db.refresh(species)
    return species_out(db, species)


@router.post("/species/import", response_model=SpeciesImportOut)
def import_species(
    file: UploadFile = File(..., description="UTF-8 CSV; header as in data/species_template.csv"),
    dry_run: bool = Query(False, description="Check the file without saving"),
    db=Depends(get_db), settings=Depends(get_settings_dep), admin: User = Depends(require_admin),
):
    """Load the team's species dataset. All-or-nothing: one bad row saves nothing.

    Species that already exist are skipped, never overwritten, so the same file
    can be imported again safely.
    """
    data = file.file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, f"File is too large (max {settings.max_upload_mb} MB)")
    try:
        rows, errors = parse_species_csv(data)
    except CsvFormatError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None

    scientific, common = set(), set()
    for common_name, scientific_name in db.execute(
        select(Species.common_name, Species.scientific_name)
    ).all():
        common.add(common_name.lower())
        if scientific_name:
            scientific.add(scientific_name.lower())

    new, skipped = [], []
    for line, item in rows:
        # Scientific name is the identity; fall back to common name without one.
        if item.scientific_name:
            duplicate = item.scientific_name.lower() in scientific
        else:
            duplicate = item.common_name.lower() in common
        if duplicate:
            skipped.append(ImportRowOut(
                line=line, message=f"{item.scientific_name or item.common_name} already exists"))
            continue
        common.add(item.common_name.lower())
        if item.scientific_name:
            scientific.add(item.scientific_name.lower())
        new.append(Species(**item.model_dump()))

    saved = not errors and not dry_run
    if saved:
        db.add_all(new)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "Species changed during the import; try again") from None
        audit("species_imported", actor_id=admin.id, count=len(new))
    return SpeciesImportOut(
        dry_run=dry_run, saved=saved, new_species=len(new), skipped=skipped,
        errors=[ImportRowOut(line=line, message=message) for line, message in errors])


@router.patch("/species/{species_id}", response_model=SpeciesOut)
def update_species(species_id: int, body: SpeciesUpdate, db=Depends(get_db),
                   _admin: User = Depends(require_admin)):
    """True partial update: only the fields sent are changed."""
    species = db.get(Species, species_id)
    if species is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Species not found")
    updates = body.model_dump(exclude_unset=True)
    if updates.get("common_name") is None and "common_name" in updates:
        raise HTTPException(422, "common_name cannot be null")
    if "scientific_name" in updates:
        _check_scientific_name_free(db, updates["scientific_name"], exclude_id=species_id)
    for key, value in updates.items():
        setattr(species, key, value)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A species with this scientific name already exists",
        ) from None
    db.refresh(species)
    return species_out(db, species)


@router.delete("/species/{species_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_species(species_id: int, db=Depends(get_db), admin: User = Depends(require_admin)):
    species = db.get(Species, species_id)
    if species is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Species not found")
    if db.scalar(select(Tree.id).where(Tree.species_id == species_id).limit(1)) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Species has recorded trees and cannot be deleted. "
            "Correct or remove those trees first.",
        )
    db.delete(species)
    db.commit()
    audit("species_deleted", actor_id=admin.id, species_id=species_id)


# ---- Zones ---------------------------------------------------------------
@router.get("/zones", response_model=list[ZoneOut])
def list_zones(response: Response, limit: int = Limit, offset: int = Offset,
               db=Depends(get_db)):
    _page(response, db.scalar(select(func.count(Zone.id))) or 0)
    zones = db.scalars(
        select(Zone).order_by(Zone.code).limit(limit).offset(offset)
    ).all()
    counts = zone_counts(db, [z.id for z in zones])
    return [zone_out(db, z, counts.get(z.id, (0, 0))) for z in zones]


@router.get("/zones/{zone_id}", response_model=ZoneOut)
def get_zone(zone_id: int, db=Depends(get_db)):
    zone = db.get(Zone, zone_id)
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Zone not found")
    return zone_out(db, zone)


@router.post("/zones", response_model=ZoneOut, status_code=status.HTTP_201_CREATED)
def create_zone(body: ZoneIn, db=Depends(get_db), _admin: User = Depends(require_admin)):
    if db.scalar(select(Zone).where(Zone.code == body.code.upper())):
        raise HTTPException(status.HTTP_409_CONFLICT, "Zone code already exists")
    zone = Zone(code=body.code.upper(), name=body.name, description=body.description)
    db.add(zone)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Zone code already exists") from None
    db.refresh(zone)
    return zone_out(db, zone)


@router.patch("/zones/{zone_id}", response_model=ZoneOut)
def update_zone(zone_id: int, body: ZoneUpdate, db=Depends(get_db),
                _admin: User = Depends(require_admin)):
    """Partial update; duplicate code returns 409, not 500."""
    zone = db.get(Zone, zone_id)
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Zone not found")
    updates = body.model_dump(exclude_unset=True)
    if updates.get("code"):
        code = updates["code"].upper()
        clash = db.scalar(
            select(Zone.id).where(Zone.code == code, Zone.id != zone_id)
        )
        if clash is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "Zone code already exists")
        updates["code"] = code
    for key, value in updates.items():
        if value is None and key in ("code", "name"):
            raise HTTPException(
                422, f"{key} cannot be null"
            )
        setattr(zone, key, value)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Zone code already exists") from None
    db.refresh(zone)
    return zone_out(db, zone)


# ---- Trees / GIS map -------------------------------------------------------
@router.get("/trees", response_model=list[TreeOut])
def list_trees(response: Response, zone_code: str | None = None,
               species_id: int | None = None,
               tree_status: str = Query("verified", alias="status",
                                        pattern="^(verified|removed)$"),
               limit: int = Limit, offset: int = Offset, db=Depends(get_db)):
    stmt = select(Tree).where(Tree.status == tree_status)
    if species_id is not None:
        stmt = stmt.where(Tree.species_id == species_id)
    if zone_code:
        stmt = stmt.join(Zone, Zone.id == Tree.zone_id).where(Zone.code == zone_code.upper())
    _page(response, db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = db.scalars(
        stmt.options(selectinload(Tree.species), selectinload(Tree.zone),
                     selectinload(Tree.source_observation))
        .order_by(Tree.id).limit(limit).offset(offset)
    ).all()
    return [tree_out(t) for t in rows]


@router.get("/trees/map")
def trees_map(db=Depends(get_db)):
    """Verified trees with coordinates as a GeoJSON FeatureCollection.

    For Karan (frontend) / Member 4 (Leaflet): feed this straight to
    L.geoJSON(). Coordinates are [longitude, latitude] per the GeoJSON spec.
    Properties include image_url (relative to the API host — prepend the
    backend origin) and verified_at for map popups. Verified trees without
    coordinates are in GET /trees but not here.
    """
    trees = db.scalars(
        select(Tree)
        .options(selectinload(Tree.species), selectinload(Tree.zone),
                 selectinload(Tree.source_observation))
        .where(Tree.status == "verified",
               Tree.latitude.is_not(None), Tree.longitude.is_not(None))
    ).all()
    features = []
    for t in trees:
        out = tree_out(t)
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [t.longitude, t.latitude]},
            "properties": {
                "tree_id": t.id,
                "species_common_name": out.species_common_name,
                "species_scientific_name": out.species_scientific_name,
                "zone_code": out.zone_code,
                "status": t.status,
                "source_observation_id": t.source_observation_id,
                "image_url": out.image_url,
                "verified_at": out.verified_at.isoformat() if out.verified_at else None,
            },
        })
    return {"type": "FeatureCollection", "features": features}


@router.patch("/trees/{tree_id}", response_model=TreeOut)
def update_tree(tree_id: int, body: TreeUpdate, db=Depends(get_db),
                admin: User = Depends(require_admin)):
    """Admin correction of a wrongly verified tree (species/zone/coords/status)."""
    tree = db.get(Tree, tree_id)
    if tree is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tree not found")
    updates = body.model_dump(exclude_unset=True)
    if ("latitude" in updates) != ("longitude" in updates):
        raise HTTPException(
            422,
            "latitude and longitude must be sent together",
        )
    if updates.get("species_id") is not None and db.get(Species, updates["species_id"]) is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "species_id does not exist")
    if updates.get("zone_id") is not None and db.get(Zone, updates["zone_id"]) is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "zone_id does not exist")
    for key, value in updates.items():
        setattr(tree, key, value)
    db.commit()
    audit("tree_updated", actor_id=admin.id, tree_id=tree_id, fields=sorted(updates))
    db.refresh(tree)
    return tree_out(tree)


@router.delete("/trees/{tree_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tree(tree_id: int, db=Depends(get_db), admin: User = Depends(require_admin)):
    """Remove a wrongly verified tree. Observations verified as it keep their
    history; their tree link is cleared."""
    tree = db.get(Tree, tree_id)
    if tree is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tree not found")
    # Explicit UPDATE first: trees and observations reference each other, so the
    # ORM may otherwise pick the wrong order and hit the foreign key.
    db.execute(update(Observation).where(Observation.verified_tree_id == tree_id)
               .values(verified_tree_id=None))
    db.delete(tree)
    db.commit()
    audit("tree_deleted", actor_id=admin.id, tree_id=tree_id)


# ---- Stats ---------------------------------------------------------------
@router.get("/stats", response_model=StatsOut)
def stats(db=Depends(get_db), settings=Depends(get_settings_dep)):
    by_status = {s: 0 for s in ("pending", "approved", "rejected", "corrected", "withdrawn")}
    for status_name, count in db.execute(
        select(Observation.status, func.count(Observation.id)).group_by(Observation.status)
    ).all():
        by_status[status_name] = count
    return StatsOut(
        total_trees=db.scalar(select(func.count(Tree.id)).where(Tree.status == "verified")) or 0,
        total_species=db.scalar(select(func.count(Species.id))) or 0,
        total_zones=db.scalar(select(func.count(Zone.id))) or 0,
        total_observations=db.scalar(select(func.count(Observation.id))) or 0,
        observations_by_status=by_status,
        ai_mode="live" if settings.ai_api_url else "mock",
    )
