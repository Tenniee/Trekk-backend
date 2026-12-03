from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_db
from app.schemas.schemas import RouteCreate, RouteOut, RouteListItem, VerifyRouteRequest
from app.services import routes as route_service
from app.services.locations import SubmissionError
from app.services.auth import get_current_user
from app.models.models import VehicleType, RouteStatus
from geoalchemy2.shape import to_shape

router = APIRouter(prefix="/routes", tags=["routes"])


def _serialize_route(route) -> dict:
    """Convert PostGIS geometry fields to lat/lng for Pydantic"""
    origin = to_shape(route.origin_geom)
    dest = to_shape(route.destination_geom)

    waypoints_out = []
    for wp in route.waypoints:
        pt = to_shape(wp.geom)
        waypoints_out.append({
            "id": wp.id,
            "location_id": wp.location_id,
            "name": wp.name,
            "lat": pt.y,
            "lng": pt.x,
            "sequence_order": wp.sequence_order,
            "is_drop_zone": wp.is_drop_zone,
            "zone_radius_m": wp.zone_radius_m,
            "is_boarding_point": wp.is_boarding_point,
            "landmark_hint": wp.landmark_hint,
        })

    return {
        "id": route.id,
        "vehicle_type": route.vehicle_type,
        "status": route.status,
        "origin_name": route.origin_name,
        "destination_name": route.destination_name,
        "origin_lat": origin.y,
        "origin_lng": origin.x,
        "destination_lat": dest.y,
        "destination_lng": dest.x,
        "typical_fare_ngn": route.typical_fare_ngn,
        "verification_count": route.verification_count,
        "notes": route.notes,
        "created_at": route.created_at,
        "waypoints": waypoints_out,
    }


@router.post("/", response_model=RouteOut, status_code=201)
async def create_route(
    body: RouteCreate,
    # TEMP (no SMS OTP yet): login is not required to submit a route.
    # To restore: add back `current_user: dict = Depends(get_current_user),`
    # as a parameter, set `contributor_id = UUID(current_user["sub"])`, and
    # call create_route(...) without `activate=True`.
    db: AsyncSession = Depends(get_db),
):
    """
    Submit a new community route (one direction).
    Origin and destination become the first and last waypoints automatically.
    TEMP: submitted without login and activated immediately (verification also needs login).
    """
    contributor_id = None
    try:
        route = await route_service.create_route(db, body, contributor_id=contributor_id, activate=True)
    except SubmissionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return RouteOut(**_serialize_route(route))


@router.get("/", response_model=list[RouteListItem])
async def list_routes(
    vehicle_type: VehicleType | None = Query(None),
    status: RouteStatus | None = Query(None, description="Default shows active routes"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """Browse all community routes with optional filters"""
    status_filter = status.value if status else RouteStatus.active.value
    routes = await route_service.list_routes(db, vehicle_type=vehicle_type, status=status_filter, limit=limit, offset=offset)
    result = []
    for r in routes:
        result.append(RouteListItem(
            id=r.id,
            vehicle_type=r.vehicle_type,
            status=r.status,
            origin_name=r.origin_name,
            destination_name=r.destination_name,
            typical_fare_ngn=r.typical_fare_ngn,
            verification_count=r.verification_count,
        ))
    return result


@router.get("/{route_id}", response_model=RouteOut)
async def get_route(route_id: UUID, db: AsyncSession = Depends(get_db)):
    """Get a single route with all its waypoints"""
    route = await route_service.get_route(db, route_id)
    if not route:
        raise HTTPException(status_code=404, detail="Route not found")
    return RouteOut(**_serialize_route(route))


@router.post("/{route_id}/verify", response_model=RouteOut)
async def verify_route(
    route_id: UUID,
    body: VerifyRouteRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Verify a route (confirm it's accurate) or report a problem.
    Requires authentication.
    3 verifications → route goes active.
    3 reports → route gets flagged for review.
    """
    user_id = UUID(current_user["sub"])
    route = await route_service.verify_route(
        db, route_id, user_id, is_report=body.is_report, note=body.note
    )
    if not route:
        raise HTTPException(status_code=404, detail="Route not found")
    return RouteOut(**_serialize_route(route))