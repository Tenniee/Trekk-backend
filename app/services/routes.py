from dataclasses import dataclass
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, func, or_, text
from sqlalchemy.orm import selectinload
from app.models.models import Route, Waypoint, RouteVerification, User, RouteStatus
from app.schemas.schemas import RouteCreate, RouteDetailsUpdate, RouteStopsUpdate, LocationRef, WaypointCreate
from app.services.locations import (
    ResolvedLocation, SubmissionError, point, resolve_location,
)


ACTIVATE_THRESHOLD = 3   # verifications needed to go active
FLAG_THRESHOLD = 3        # reports needed to get flagged
ENDPOINT_ZONE_RADIUS_M = 150


@dataclass
class _Stop:
    resolved: ResolvedLocation
    is_boarding_point: bool
    is_drop_zone: bool
    zone_radius_m: int
    landmark_hint: str | None = None


async def _resolve_sequence(
    db: AsyncSession,
    origin_ref: LocationRef,
    destination_ref: LocationRef,
    waypoint_refs: list[WaypointCreate],
    user_id: UUID | None,
) -> tuple[ResolvedLocation, ResolvedLocation, list[_Stop]]:
    """
    Turn the places a contributor (or admin) picked into the full ordered
    sequence: origin, stops..., destination. Every place is resolved to a
    shared Location. Used by both create_route and replace_route_stops.
    """
    # ── Resolve every place to a shared Location ──────────────────────────────
    try:
        origin = await resolve_location(db, origin_ref, user_id)
        destination = await resolve_location(db, destination_ref, user_id)

        if origin.location.id == destination.location.id:
            raise SubmissionError("Start and end can't be the same place")

        middle: list[_Stop] = []
        for wp in waypoint_refs:
            resolved = await resolve_location(db, wp, user_id)
            middle.append(_Stop(
                resolved=resolved,
                is_boarding_point=wp.is_boarding_point,
                is_drop_zone=wp.is_drop_zone,
                zone_radius_m=wp.zone_radius_m,
                landmark_hint=wp.landmark_hint,
            ))
    except SubmissionError:
        await db.rollback()
        raise

    # ── Build the full ordered sequence: origin, stops..., destination ────────
    sequence = (
        [_Stop(origin, True, False, ENDPOINT_ZONE_RADIUS_M)]
        + middle
        + [_Stop(destination, False, True, ENDPOINT_ZONE_RADIUS_M)]
    )

    # Same place twice in a row (e.g. contributor re-added the start as a stop)
    # collapses into one waypoint; flags are merged.
    stops: list[_Stop] = []
    for s in sequence:
        if stops and stops[-1].resolved.location.id == s.resolved.location.id:
            prev = stops[-1]
            prev.is_boarding_point = prev.is_boarding_point or s.is_boarding_point
            prev.is_drop_zone = prev.is_drop_zone or s.is_drop_zone
            prev.zone_radius_m = max(prev.zone_radius_m, s.zone_radius_m)
            prev.landmark_hint = prev.landmark_hint or s.landmark_hint
            continue
        stops.append(s)

    return origin, destination, stops


@dataclass
class CreatedRoute:
    route: Route
    return_route_id: UUID | None = None
    return_status: str = "none"   # "none" | "created" | "already_exists"


async def _add_route(
    db: AsyncSession,
    data: RouteCreate,
    contributor_id: UUID | None,
    activate: bool,
) -> tuple[Route, ResolvedLocation, ResolvedLocation]:
    """Resolve the places, then add the route and its waypoints. Does not commit."""
    origin, destination, stops = await _resolve_sequence(
        db, data.origin, data.destination, data.waypoints, contributor_id,
    )

    # ── Save ───────────────────────────────────────────────────────────────────
    route = Route(
        vehicle_type=data.vehicle_type,
        origin_name=origin.label,
        destination_name=destination.label,
        origin_geom=point(origin.lat, origin.lng),
        destination_geom=point(destination.lat, destination.lng),
        typical_fare_ngn=data.typical_fare_ngn,
        notes=data.notes,
        contributor_id=contributor_id,
        status=RouteStatus.active if activate else RouteStatus.pending,
    )
    db.add(route)
    await db.flush()  # get route.id before adding waypoints

    for i, s in enumerate(stops):
        db.add(Waypoint(
            route_id=route.id,
            location_id=s.resolved.location.id,
            name=s.resolved.label,
            sequence_order=i,
            geom=point(s.resolved.lat, s.resolved.lng),
            is_drop_zone=s.is_drop_zone,
            zone_radius_m=s.zone_radius_m,
            is_boarding_point=s.is_boarding_point,
            landmark_hint=s.landmark_hint,
        ))

    return route, origin, destination


async def _way_back_exists(
    db: AsyncSession,
    vehicle_type,
    from_location_id: UUID,
    to_location_id: UUID,
) -> bool:
    """Is there already a (not switched off) route for this vehicle going from
    `from_location_id` to `to_location_id`? Matches on the first and last stop."""
    row = (await db.execute(
        text("""
            SELECT r.id FROM routes r
            WHERE r.vehicle_type::text = :vehicle
              AND r.status::text <> 'inactive'
              AND (SELECT w.location_id FROM waypoints w
                    WHERE w.route_id = r.id ORDER BY w.sequence_order ASC LIMIT 1) = :from_loc
              AND (SELECT w.location_id FROM waypoints w
                    WHERE w.route_id = r.id ORDER BY w.sequence_order DESC LIMIT 1) = :to_loc
            LIMIT 1
        """),
        {
            "vehicle": getattr(vehicle_type, "value", vehicle_type),
            "from_loc": from_location_id,
            "to_loc": to_location_id,
        },
    )).first()
    return row is not None


async def create_route(
    db: AsyncSession,
    data: RouteCreate,
    contributor_id: UUID | None = None,
    activate: bool = False,   # TEMP: skip the verification step (no login yet)
) -> CreatedRoute:
    route, origin, destination = await _add_route(db, data, contributor_id, activate)
    created = 1
    return_route = None
    return_status = "none"

    # "Does it also go back the same way?" -> save the way back as its own route
    # (one route = one direction), unless that direction already exists.
    if data.also_return:
        if await _way_back_exists(db, data.vehicle_type, destination.location.id, origin.location.id):
            return_status = "already_exists"
        else:
            way_back = RouteCreate(
                vehicle_type=data.vehicle_type,
                origin=data.destination,
                destination=data.origin,
                typical_fare_ngn=data.typical_fare_ngn,
                notes=data.notes,
                waypoints=list(reversed(data.waypoints)),
            )
            return_route, _, _ = await _add_route(db, way_back, contributor_id, activate)
            return_status = "created"
            created = 2

    # Update contributor stats
    if contributor_id:
        await db.execute(
            update(User)
            .where(User.id == contributor_id)
            .values(contribution_count=User.contribution_count + created)
        )

    route_id = route.id
    return_route_id = return_route.id if return_route is not None else None
    await db.commit()

    route = await _reload_route(db, route_id)
    return CreatedRoute(route=route, return_route_id=return_route_id, return_status=return_status)


async def get_route(db: AsyncSession, route_id: UUID) -> Route | None:
    result = await db.execute(
        select(Route)
        .options(selectinload(Route.waypoints))
        .where(Route.id == route_id)
    )
    return result.scalar_one_or_none()


async def list_routes(
    db: AsyncSession,
    vehicle_type: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Route]:
    q = select(Route).options(selectinload(Route.waypoints))
    if vehicle_type:
        q = q.where(Route.vehicle_type == vehicle_type)
    if status:
        q = q.where(Route.status == status)
    q = q.order_by(Route.verification_count.desc()).limit(limit).offset(offset)
    result = await db.execute(q)
    return result.scalars().all()


async def verify_route(
    db: AsyncSession,
    route_id: UUID,
    user_id: UUID,
    is_report: bool = False,
    note: str | None = None,
) -> Route | None:
    route = await get_route(db, route_id)
    if not route:
        return None

    # Prevent duplicate verifications from same user
    existing = await db.execute(
        select(RouteVerification).where(
            RouteVerification.route_id == route_id,
            RouteVerification.user_id == user_id,
        )
    )
    if existing.scalar_one_or_none():
        return route  # already verified by this user

    verification = RouteVerification(
        route_id=route_id,
        user_id=user_id,
        is_report=is_report,
        note=note,
    )
    db.add(verification)

    if is_report:
        route.report_count += 1
        if route.report_count >= FLAG_THRESHOLD:
            route.status = RouteStatus.flagged
    else:
        route.verification_count += 1
        if route.verification_count >= ACTIVATE_THRESHOLD and route.status == RouteStatus.pending:
            route.status = RouteStatus.active

        # Update user verification count
        await db.execute(
            update(User)
            .where(User.id == user_id)
            .values(verification_count=User.verification_count + 1)
        )

    await db.commit()
    await db.refresh(route)
    return route


# ── Editing existing routes (admin-ready) ──────────────────────────────────────
# Who is allowed to call these is decided at the API layer
# (see require_admin in the routes router), so moving them behind real admin
# accounts later does not change anything here.

async def _reload_route(db: AsyncSession, route_id: UUID) -> Route:
    result = await db.execute(
        select(Route)
        .options(selectinload(Route.waypoints))
        .where(Route.id == route_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


async def search_routes(
    db: AsyncSession,
    status: RouteStatus | None = None,
    vehicle_type: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Route]:
    """Any status (None = all), optional name search on start/end, newest first."""
    stmt = select(Route)
    if status:
        stmt = stmt.where(Route.status == status)
    if vehicle_type:
        stmt = stmt.where(Route.vehicle_type == vehicle_type)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Route.origin_name.ilike(like), Route.destination_name.ilike(like)))
    stmt = stmt.order_by(Route.created_at.desc()).limit(limit).offset(offset)
    result = await db.execute(stmt)
    return result.scalars().all()


async def update_route_details(
    db: AsyncSession,
    route_id: UUID,
    changes: RouteDetailsUpdate,
) -> Route | None:
    """Change vehicle type, fare, notes or status. Only the fields sent are touched."""
    route = await get_route(db, route_id)
    if not route:
        return None

    sent = changes.model_dump(exclude_unset=True)
    # vehicle_type and status can't be empty; fare and notes can be cleared.
    if sent.get("vehicle_type") is not None:
        route.vehicle_type = sent["vehicle_type"]
    if sent.get("status") is not None:
        route.status = sent["status"]
    if "typical_fare_ngn" in sent:
        route.typical_fare_ngn = sent["typical_fare_ngn"]
    if "notes" in sent:
        notes = (sent["notes"] or "").strip()
        route.notes = notes or None

    await db.commit()
    return await _reload_route(db, route_id)


async def replace_route_stops(
    db: AsyncSession,
    route_id: UUID,
    data: RouteStopsUpdate,
    editor_id: UUID | None = None,
) -> Route | None:
    """
    Replace the route's whole stop sequence (start, stops in order, end).
    Places are resolved to shared Locations exactly like on submission, so
    renames become aliases and nothing is duplicated.
    """
    route = await get_route(db, route_id)
    if not route:
        return None

    origin, destination, stops = await _resolve_sequence(
        db, data.origin, data.destination, data.waypoints, editor_id,
    )

    route.origin_name = origin.label
    route.destination_name = destination.label
    route.origin_geom = point(origin.lat, origin.lng)
    route.destination_geom = point(destination.lat, destination.lng)

    route.waypoints.clear()   # delete-orphan removes the old rows
    for i, s in enumerate(stops):
        route.waypoints.append(Waypoint(
            location_id=s.resolved.location.id,
            name=s.resolved.label,
            sequence_order=i,
            geom=point(s.resolved.lat, s.resolved.lng),
            is_drop_zone=s.is_drop_zone,
            zone_radius_m=s.zone_radius_m,
            is_boarding_point=s.is_boarding_point,
            landmark_hint=s.landmark_hint,
        ))

    await db.commit()
    return await _reload_route(db, route_id)


async def delete_route(db, route) -> None:
    await db.delete(route)
    await db.commit()