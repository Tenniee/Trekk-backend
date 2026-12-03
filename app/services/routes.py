from dataclasses import dataclass
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, func
from sqlalchemy.orm import selectinload
from app.models.models import Route, Waypoint, RouteVerification, User, RouteStatus
from app.schemas.schemas import RouteCreate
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


async def create_route(
    db: AsyncSession,
    data: RouteCreate,
    contributor_id: UUID | None = None,
    activate: bool = False,   # TEMP: skip the verification step (no login yet)
) -> Route:
    # ── Resolve every place to a shared Location ──────────────────────────────
    try:
        origin = await resolve_location(db, data.origin, contributor_id)
        destination = await resolve_location(db, data.destination, contributor_id)

        if origin.location.id == destination.location.id:
            raise SubmissionError("Start and end can't be the same place")

        middle: list[_Stop] = []
        for wp in data.waypoints:
            resolved = await resolve_location(db, wp, contributor_id)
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

    # Update contributor stats
    if contributor_id:
        await db.execute(
            update(User)
            .where(User.id == contributor_id)
            .values(contribution_count=User.contribution_count + 1)
        )

    route_id = route.id
    await db.commit()

    stmt = (
        select(Route)
        .options(selectinload(Route.waypoints))
        .where(Route.id == route_id)
    )

    result = await db.execute(stmt)
    route = result.scalar_one()

    return route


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