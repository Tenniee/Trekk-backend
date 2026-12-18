import secrets
from uuid import UUID
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_db
from app.schemas.schemas import (
    RouteCreate, RouteOut, RouteListItem, VerifyRouteRequest,
    AdminRouteListItem, RouteDetailsUpdate, RouteStopsUpdate,
)
from app.services import routes as route_service
from app.services.locations import SubmissionError
from app.services.auth import get_current_user
from app.models.models import VehicleType, RouteStatus
from geoalchemy2.shape import to_shape
from app.config import get_settings

settings = get_settings()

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
        created = await route_service.create_route(db, body, contributor_id=contributor_id, activate=True)
    except SubmissionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    out = _serialize_route(created.route)
    out["return_route_id"] = created.return_route_id
    out["return_status"] = created.return_status
    return RouteOut(**out)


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

import secrets
from uuid import UUID
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_db
from app.schemas.schemas import (
    RouteCreate, RouteOut, RouteListItem, VerifyRouteRequest,
    AdminRouteListItem, RouteDetailsUpdate, RouteStopsUpdate,
    RouteDeleteRequest, RoutesDeleted, ReverseRouteInfo,
)
from app.services import routes as route_service
from app.services.locations import SubmissionError
from app.services.auth import get_current_user
from app.models.models import VehicleType, RouteStatus
from geoalchemy2.shape import to_shape
from app.config import get_settings

settings = get_settings()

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
        created = await route_service.create_route(db, body, contributor_id=contributor_id, activate=True)
    except SubmissionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    out = _serialize_route(created.route)
    out["return_route_id"] = created.return_route_id
    out["return_status"] = created.return_status
    return RouteOut(**out)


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


# ══════════════════════════════════════════════════════════════════════════════
# Admin: edit routes that already exist
# Register in your app with:  app.include_router(<this module>.admin_router, prefix="/api/v1")
# ══════════════════════════════════════════════════════════════════════════════

async def require_admin(x_admin_key: str | None = Header(default=None)):
    """
    TEMPORARY guard until real admin accounts exist.
      - If ADMIN_API_KEY is set (add `admin_api_key: str = ""` to Settings and put it
        in .env), the request must send it in the X-Admin-Key header.
      - If it is NOT set, editing is open in development and refused everywhere else.
    When login/roles are ready, replace the body of this one function with a
    check on the current user's role. Nothing else here needs to change.
    """
    expected = getattr(settings, "admin_api_key", "") or ""
    if expected:
        if not x_admin_key or not secrets.compare_digest(x_admin_key.encode(), expected.encode()):
            raise HTTPException(status_code=401, detail="Admin key required")
        return
    if settings.environment != "development":
        raise HTTPException(status_code=403, detail="Route editing is disabled. Set ADMIN_API_KEY on the server.")


admin_router = APIRouter(
    prefix="/admin/routes",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


@admin_router.get("/", response_model=list[AdminRouteListItem])
async def admin_list_routes(
    status: RouteStatus | None = Query(None, description="Leave empty for every status"),
    vehicle_type: VehicleType | None = Query(None),
    q: str | None = Query(None, max_length=100, description="Search start/end names"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """All routes, any status, newest first."""
    routes = await route_service.search_routes(
        db, status=status, vehicle_type=vehicle_type, q=q, limit=limit, offset=offset,
    )
    return [
        AdminRouteListItem(
            id=r.id,
            vehicle_type=r.vehicle_type,
            status=r.status,
            origin_name=r.origin_name,
            destination_name=r.destination_name,
            typical_fare_ngn=r.typical_fare_ngn,
            verification_count=r.verification_count,
            report_count=r.report_count,
            created_at=r.created_at,
        )
        for r in routes
    ]


@admin_router.get("/{route_id}", response_model=RouteOut)
async def admin_get_route(route_id: UUID, db: AsyncSession = Depends(get_db)):
    route = await route_service.get_route(db, route_id)
    if not route:
        raise HTTPException(status_code=404, detail="Route not found")
    return RouteOut(**_serialize_route(route))


@admin_router.patch("/{route_id}", response_model=RouteOut)
async def admin_update_route(
    route_id: UUID,
    body: RouteDetailsUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Change vehicle type, fare, notes or status. Only the fields you send change."""
    route = await route_service.update_route_details(db, route_id, body)
    if not route:
        raise HTTPException(status_code=404, detail="Route not found")
    return RouteOut(**_serialize_route(route))


@admin_router.put("/{route_id}/stops", response_model=RouteOut)
async def admin_replace_stops(
    route_id: UUID,
    body: RouteStopsUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Replace the whole stop sequence: start, stops in order, end."""
    try:
        route = await route_service.replace_route_stops(db, route_id, body)
    except SubmissionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not route:
        raise HTTPException(status_code=404, detail="Route not found")
    return RouteOut(**_serialize_route(route))


@admin_router.post("/delete", response_model=RoutesDeleted)
async def admin_delete_routes(
    body: RouteDeleteRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Permanently delete several routes at once (up to 200).
    Active routes are skipped: set them to inactive first.
    """
    ids = list(dict.fromkeys(body.ids))
    deleted = await route_service.delete_routes(db, ids)
    return RoutesDeleted(deleted=deleted, skipped=len(ids) - deleted)


@admin_router.delete("/{route_id}")
async def admin_delete_route(route_id: UUID, db: AsyncSession = Depends(get_db)):
    """Permanently delete a route that isn't live."""
    route = await route_service.get_route(db, route_id)
    if not route:
        raise HTTPException(status_code=404, detail="Route not found")

    current = getattr(route.status, "value", route.status)  # works for enum or string
    if current == RouteStatus.active.value:
        raise HTTPException(status_code=409, detail="Set this route to inactive before deleting it")

    await route_service.delete_route(db, route)
    return {"deleted": str(route_id)}


# ── The way back ───────────────────────────────────────────────────────────────

def _reverse_info(route) -> ReverseRouteInfo:
    if route is None:
        return ReverseRouteInfo(exists=False)
    return ReverseRouteInfo(
        exists=True, route_id=route.id, status=route.status,
        origin_name=route.origin_name, destination_name=route.destination_name,
    )


@admin_router.get("/{route_id}/reverse", response_model=ReverseRouteInfo)
async def admin_get_reverse(route_id: UUID, db: AsyncSession = Depends(get_db)):
    """Is there a route going the other way (same vehicle, end to start)?"""
    route = await route_service.get_route(db, route_id)
    if not route:
        raise HTTPException(status_code=404, detail="Route not found")
    return _reverse_info(await route_service.find_reverse_route(db, route))


@admin_router.post("/{route_id}/reverse", response_model=ReverseRouteInfo)
async def admin_create_reverse(route_id: UUID, db: AsyncSession = Depends(get_db)):
    """Create the way back from this route's saved stops, turned round."""
    try:
        back, created = await route_service.create_reverse_route(db, route_id)
    except SubmissionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if back is None:
        raise HTTPException(status_code=404, detail="Route not found")
    if not created:
        raise HTTPException(status_code=409, detail="This route already has a way back")
    return _reverse_info(back)


@admin_router.post("/{route_id}/reverse/sync", response_model=ReverseRouteInfo)
async def admin_sync_reverse(route_id: UUID, db: AsyncSession = Depends(get_db)):
    """Overwrite the way back's stops with this route's stops, turned round."""
    try:
        back = await route_service.sync_reverse_route(db, route_id)
    except SubmissionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if back is None:
        raise HTTPException(status_code=404, detail="Route not found")
    return _reverse_info(back)