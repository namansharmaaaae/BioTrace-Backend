"""ORM -> response-schema helpers (counts/zones computed from verified trees)."""
from sqlalchemy import func, select

from .models import Species, Tree, Zone
from .schemas import ObservationOut, SpeciesOut, TreeOut, VerificationRecordOut, ZoneOut


def zone_counts(db, zone_ids: list[int]) -> dict[int, tuple[int, int]]:
    """{zone_id: (tree_count, species_count)} in ONE query (no N+1)."""
    if not zone_ids:
        return {}
    rows = db.execute(
        select(
            Tree.zone_id,
            func.count(Tree.id),
            func.count(func.distinct(Tree.species_id)),
        )
        .where(Tree.zone_id.in_(zone_ids), Tree.status == "verified")
        .group_by(Tree.zone_id)
    ).all()
    return {zone_id: (trees, species) for zone_id, trees, species in rows}


def zone_out(db, zone: Zone, counts: tuple[int, int] | None = None) -> ZoneOut:
    tree_count, species_count = counts if counts is not None else zone_counts(db, [zone.id]).get(zone.id, (0, 0))
    return ZoneOut(
        id=zone.id, code=zone.code, name=zone.name, description=zone.description,
        tree_count=tree_count, species_count=species_count,
    )


def species_aggregates(db, species_ids: list[int]):
    """({species_id: tree_count}, {species_id: [zone codes]}) in two queries."""
    counts: dict[int, int] = {}
    zones: dict[int, list[str]] = {}
    if not species_ids:
        return counts, zones
    for species_id, count in db.execute(
        select(Tree.species_id, func.count(Tree.id))
        .where(Tree.species_id.in_(species_ids), Tree.status == "verified")
        .group_by(Tree.species_id)
    ).all():
        counts[species_id] = count
    for species_id, code in db.execute(
        select(Tree.species_id, Zone.code)
        .join(Zone, Zone.id == Tree.zone_id)
        .where(Tree.species_id.in_(species_ids), Tree.status == "verified")
        .distinct()
        .order_by(Zone.code)
    ).all():
        zones.setdefault(species_id, []).append(code)
    return counts, zones


def species_out(db, species: Species, aggregates=None) -> SpeciesOut:
    if aggregates is None:
        aggregates = species_aggregates(db, [species.id])
    counts, zones = aggregates
    data = {c.name: getattr(species, c.name) for c in Species.__table__.columns}
    data.pop("created_at", None)
    data.pop("updated_at", None)
    return SpeciesOut(
        **data,
        tree_count=counts.get(species.id, 0),
        zones=zones.get(species.id, []),
    )


def tree_out(tree: Tree) -> TreeOut:
    obs = tree.source_observation
    return TreeOut(
        id=tree.id,
        species_id=tree.species_id,
        species_common_name=tree.species.common_name if tree.species else None,
        species_scientific_name=tree.species.scientific_name if tree.species else None,
        zone_id=tree.zone_id,
        zone_code=tree.zone.code if tree.zone else None,
        latitude=tree.latitude,
        longitude=tree.longitude,
        status=tree.status,
        source_observation_id=tree.source_observation_id,
        image_url=f"/uploads/{obs.image_path}" if obs else None,
        verified_at=(obs.reviewed_at if obs and obs.reviewed_at else tree.created_at),
        created_at=tree.created_at,
    )


def observation_out(obs) -> ObservationOut:
    tree = obs.verified_tree or obs.tree
    species = tree.species if tree else None
    warnings = []
    if obs.status in ("approved", "corrected") and (
        obs.latitude is None or obs.longitude is None
    ):
        warnings.append(
            "No coordinates: this verified tree will not appear on the GIS map."
        )
    return ObservationOut(
        id=obs.id,
        user_id=obs.user_id,
        image_url=f"/uploads/{obs.image_path}",
        zone_id=obs.zone_id,
        zone_code=obs.zone.code if obs.zone else None,
        latitude=obs.latitude,
        longitude=obs.longitude,
        notes=obs.notes,
        organ=obs.organ,
        predicted_species_name=obs.predicted_species_name,
        predicted_scientific_name=obs.predicted_scientific_name,
        ai_confidence=obs.ai_confidence,
        ai_mode=obs.ai_mode,
        status=obs.status,
        reviewer_id=obs.reviewer_id,
        review_note=obs.review_note,
        reviewed_at=obs.reviewed_at,
        verified_species_name=species.common_name if species else None,
        verified_scientific_name=species.scientific_name if species else None,
        tree_id=tree.id if tree else None,
        warnings=warnings,
        created_at=obs.created_at,
    )


def verification_record_out(record) -> VerificationRecordOut:
    species = record.approved_species
    return VerificationRecordOut(
        id=record.id,
        observation_id=record.observation_id,
        reviewer_id=record.reviewer_id,
        action=record.action,
        corrected_species_name=record.corrected_species_name,
        corrected_scientific_name=record.corrected_scientific_name,
        approved_species_id=record.approved_species_id,
        approved_species_name=species.common_name if species else None,
        approved_scientific_name=species.scientific_name if species else None,
        note=record.note,
        created_at=record.created_at,
    )
