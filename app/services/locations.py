"""
Shared Location service
=======================
One physical place = one Location, many names (aliases).

resolve_location() is the single entry point used when a route is submitted:
  1. explicit location_id          -> reuse it
  2. same Google place id          -> reuse it
  3. an existing Location within MERGE_RADIUS_M -> reuse it
  4. otherwise                     -> create a new (pending) Location
The name the contributor used is saved as an alias, so "Jojo" and "Fadeyi"
end up on the same Location instead of two unrelated waypoints.
"""

import re
from dataclasses import dataclass
from uuid import UUID

from geoalchemy2.functions import ST_MakePoint, ST_SetSRID
from geoalchemy2.shape import to_shape
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.models import Location, LocationAlias, LocationSource, LocationStatus
from app.schemas.schemas import LocationRef

# Two submissions closer than this are treated as the same physical place.
# Kept small on purpose: stops on opposite sides of a road can be ~20-40m apart.
MERGE_RADIUS_M = 30


class SubmissionError(ValueError):
    """A contributor-facing validation problem (shown to the user as a 422)."""


@dataclass
class ResolvedLocation:
    location: Location
    label: str        # the name the contributor used (or the location's preferred name)
    lat: float
    lng: float


def point(lat: float, lng: float):
    return ST_SetSRID(ST_MakePoint(lng, lat), 4326)


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def _like_escape(s: str) -> str:
    return s.replace("!", "!!").replace("%", "!%").replace("_", "!_")


# ── Lookups ────────────────────────────────────────────────────────────────────

async def get_location(db: AsyncSession, location_id: UUID) -> Location | None:
    result = await db.execute(
        select(Location)
        .options(selectinload(Location.aliases))
        .where(Location.id == location_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def _find_by_place_id(db: AsyncSession, place_id: str) -> Location | None:
    result = await db.execute(
        select(Location)
        .where(Location.google_place_id == place_id, Location.status != LocationStatus.flagged)
        .limit(1)
    )
    return result.scalars().first()


async def _find_nearby(db: AsyncSession, lat: float, lng: float, radius_m: int) -> Location | None:
    row = (await db.execute(
        text("""
            SELECT id FROM locations
            WHERE status <> 'flagged'
              AND ST_DWithin(
                    geom::geography,
                    ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                    :radius
              )
            ORDER BY ST_Distance(
                    geom::geography,
                    ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
            )
            LIMIT 1
        """),
        {"lat": lat, "lng": lng, "radius": radius_m},
    )).first()
    if not row:
        return None
    return await db.get(Location, row[0])


async def search_locations(
    db: AsyncSession,
    q: str,
    lat: float | None = None,
    lng: float | None = None,
    limit: int = 8,
) -> list[dict]:
    """
    Search by preferred name OR any alias. Ranking: exact > prefix > contains,
    then nearest to (lat, lng) if given, then alphabetical.
    """
    norm = normalize_name(q)
    if len(norm) < 2:
        return []
    esc = _like_escape(norm)

    rows = (await db.execute(
        text("""
            WITH matches AS (
                SELECT l.id,
                       MIN(CASE
                           WHEN lower(l.preferred_name) = :q OR a.name_normalized = :q THEN 0
                           WHEN lower(l.preferred_name) LIKE :prefix ESCAPE '!'
                             OR a.name_normalized LIKE :prefix ESCAPE '!' THEN 1
                           ELSE 2
                       END) AS rank
                FROM locations l
                LEFT JOIN location_aliases a ON a.location_id = l.id
                WHERE l.status <> 'flagged'
                  AND (lower(l.preferred_name) LIKE :contains ESCAPE '!'
                       OR a.name_normalized LIKE :contains ESCAPE '!')
                GROUP BY l.id
            )
            SELECT
                l.id, l.preferred_name, l.google_place_id, l.landmark_description,
                l.locality, l.source, l.status,
                ST_Y(l.geom::geometry) AS lat,
                ST_X(l.geom::geometry) AS lng,
                COALESCE(
                    (SELECT array_agg(a2.name ORDER BY a2.name)
                       FROM location_aliases a2 WHERE a2.location_id = l.id),
                    ARRAY[]::varchar[]
                ) AS aliases,
                CASE WHEN CAST(:lat AS double precision) IS NULL THEN NULL
                     ELSE ST_Distance(
                            l.geom::geography,
                            ST_SetSRID(ST_MakePoint(
                                CAST(:lng AS double precision),
                                CAST(:lat AS double precision)), 4326)::geography)
                END AS distance_m
            FROM matches m
            JOIN locations l ON l.id = m.id
            ORDER BY m.rank, distance_m NULLS LAST, l.preferred_name
            LIMIT :limit
        """),
        {
            "q": norm,
            "prefix": f"{esc}%",
            "contains": f"%{esc}%",
            "lat": lat if (lat is not None and lng is not None) else None,
            "lng": lng if (lat is not None and lng is not None) else None,
            "limit": limit,
        },
    )).mappings().all()
    return [dict(r) for r in rows]


def serialize_location(loc: Location) -> dict:
    """ORM Location (with aliases loaded) -> dict for LocationOut."""
    pt = to_shape(loc.geom)
    return {
        "id": loc.id,
        "preferred_name": loc.preferred_name,
        "lat": pt.y,
        "lng": pt.x,
        "google_place_id": loc.google_place_id,
        "landmark_description": loc.landmark_description,
        "locality": loc.locality,
        "source": loc.source,
        "status": loc.status,
        "aliases": [a.name for a in loc.aliases],
        "distance_m": None,
    }


# ── Writes ─────────────────────────────────────────────────────────────────────

async def ensure_alias(
    db: AsyncSession,
    location: Location,
    name: str,
    user_id: UUID | None,
) -> None:
    """Attach `name` to the location unless it's already its name or an alias."""
    norm = normalize_name(name)
    if not norm or norm == normalize_name(location.preferred_name):
        return

    existing = await db.execute(
        select(LocationAlias.id).where(
            LocationAlias.location_id == location.id,
            LocationAlias.name_normalized == norm,
        )
    )
    if existing.first():
        return

    try:
        async with db.begin_nested():
            db.add(LocationAlias(
                location_id=location.id,
                name=name.strip(),
                name_normalized=norm,
                contributed_by=user_id,
            ))
    except IntegrityError:
        pass  # a concurrent request added the same alias


async def resolve_location(
    db: AsyncSession,
    ref: LocationRef,
    user_id: UUID | None,
) -> ResolvedLocation:
    location: Location | None = None

    if ref.location_id is not None:
        location = await db.get(Location, ref.location_id)
        if location is None or location.status == LocationStatus.flagged:
            raise SubmissionError("That place no longer exists. Search for it again.")
    else:
        if ref.google_place_id:
            location = await _find_by_place_id(db, ref.google_place_id)
        if location is None:
            location = await _find_nearby(db, ref.lat, ref.lng, MERGE_RADIUS_M)

    if location is None:
        location = Location(
            preferred_name=ref.name,
            geom=point(ref.lat, ref.lng),
            google_place_id=ref.google_place_id,
            source=ref.source,
            status=LocationStatus.pending,
            created_by=user_id,
        )
        db.add(location)
        await db.flush()   # assigns location.id
        lat, lng = ref.lat, ref.lng
    else:
        pt = to_shape(location.geom)
        lat, lng = pt.y, pt.x

    label = ref.name or location.preferred_name
    await ensure_alias(db, location, label, user_id)

    return ResolvedLocation(location=location, label=label, lat=lat, lng=lng)