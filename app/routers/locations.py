from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_db
from app.schemas.schemas import LocationOut, LocationCreate, LocationRef, AliasCreate
from app.services import locations as location_service
from app.services.locations import SubmissionError
from app.services.auth import get_current_user

router = APIRouter(prefix="/locations", tags=["locations"])


@router.get("/search", response_model=list[LocationOut])
async def search_locations(
    q: str = Query(..., min_length=2, max_length=100),
    lat: float | None = Query(None, ge=-90, le=90, description="Bias results towards this point"),
    lng: float | None = Query(None, ge=-180, le=180),
    limit: int = Query(8, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
):
    """Search community locations by name or any alias (e.g. 'Jojo' finds the Fadeyi stop)."""
    rows = await location_service.search_locations(db, q, lat=lat, lng=lng, limit=limit)
    return [LocationOut(**r) for r in rows]


@router.get("/{location_id}", response_model=LocationOut)
async def get_location(location_id: UUID, db: AsyncSession = Depends(get_db)):
    loc = await location_service.get_location(db, location_id)
    if not loc:
        raise HTTPException(status_code=404, detail="Location not found")
    return LocationOut(**location_service.serialize_location(loc))


@router.post("/", response_model=LocationOut, status_code=201)
async def create_location(
    body: LocationCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Add a place. If a Location already exists at the same Google place or within
    a few metres, that one is reused and the name is added to it as an alias.
    """
    user_id = UUID(current_user["sub"])
    ref = LocationRef(
        name=body.name, lat=body.lat, lng=body.lng,
        google_place_id=body.google_place_id, source=body.source,
    )
    try:
        resolved = await location_service.resolve_location(db, ref, user_id)
    except SubmissionError as e:
        raise HTTPException(status_code=422, detail=str(e))

    location_id = resolved.location.id
    if body.landmark_description and not resolved.location.landmark_description:
        resolved.location.landmark_description = body.landmark_description
    await db.commit()

    loc = await location_service.get_location(db, location_id)
    return LocationOut(**location_service.serialize_location(loc))


@router.post("/{location_id}/aliases", response_model=LocationOut)
async def add_alias(
    location_id: UUID,
    body: AliasCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Add another local name for an existing place."""
    user_id = UUID(current_user["sub"])
    loc = await location_service.get_location(db, location_id)
    if not loc:
        raise HTTPException(status_code=404, detail="Location not found")

    await location_service.ensure_alias(db, loc, body.name, user_id)
    await db.commit()

    loc = await location_service.get_location(db, location_id)
    return LocationOut(**location_service.serialize_location(loc))