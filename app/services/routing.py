"""
TrekkNG Routing Engine
======================
Finds the best journey options between two coordinates by:
 
1. Finding all routes whose waypoints are near the origin (boarding candidates)
2. Finding all routes whose waypoints are near the destination (alighting candidates)
3. Matching single-leg journeys (same route covers both origin AND destination)
4. Matching multi-leg journeys (two routes that share a transfer waypoint)
 
The 3 journey cases:
  Case 1: Walk → Board → Ride → Alight at transfer → Walk → Board → Ride → Walk to dest
  Case 2: Walk → Board → Ride → Arrive at destination terminus
  Case 3: Walk → Board → Ride → Mid-route drop at zone → Walk to dest  ← most common
 
PostGIS does the heavy lifting:
  ST_DWithin   — find waypoints within N meters of a point
  ST_Distance  — exact distance between two points
  ST_MakeLine  — build route line from ordered waypoints
"""
 
import math
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text, select
from app.models.models import Route, Waypoint, VehicleType
from app.schemas.schemas import (
    JourneyLeg, JourneyOption, JourneySearchResponse
)
from app.config import get_settings
 
settings = get_settings()
 
WALK_SPEED_MPS = 1.2          # ~4.3 km/h, realistic Lagos pedestrian speed
AVG_VEHICLE_SPEED_MPS = 5.5   # ~20 km/h, accounting for Lagos traffic
MIN_VERIFICATIONS = 3          # Route must have this many verifications to appear
 
 
async def find_journeys(
    db: AsyncSession,
    origin_lat: float,
    origin_lng: float,
    destination_lat: float,
    destination_lng: float,
    origin_name: str = "Your location",
    destination_name: str = "Destination",
) -> JourneySearchResponse:
 
    boarding_radius = settings.boarding_radius_m
    walking_radius = settings.walking_radius_m
 
    # ── Step 1: Find candidate routes near origin ──────────────────────────────
    # Get all active routes that have a waypoint within boarding_radius of origin
    origin_routes = await _get_routes_near_point(
        db, origin_lat, origin_lng, boarding_radius
    )
 
    # ── Step 2: Find candidate routes near destination ─────────────────────────
    dest_routes = await _get_routes_near_point(
        db, destination_lat, destination_lng, walking_radius
    )
 
    origin_route_ids = {r["route_id"] for r in origin_routes}
    dest_route_ids = {r["route_id"] for r in dest_routes}
 
    options: list[JourneyOption] = []
 
    # ── Case 2 & 3: Single-leg journeys ───────────────────────────────────────
    # Routes that appear in BOTH origin_routes and dest_routes
    direct_route_ids = origin_route_ids & dest_route_ids
 
    for route_id in direct_route_ids:
        board_info = next(r for r in origin_routes if r["route_id"] == route_id)
        alight_info = next(r for r in dest_routes if r["route_id"] == route_id)
 
        # Make sure we board BEFORE we alight (correct direction of travel)
        if board_info["sequence_order"] >= alight_info["sequence_order"]:
            continue
 
        option = await _build_single_leg_journey(
            db,
            route_id=route_id,
            origin_lat=origin_lat, origin_lng=origin_lng,
            destination_lat=destination_lat, destination_lng=destination_lng,
            origin_name=origin_name, destination_name=destination_name,
            board_info=board_info,
            alight_info=alight_info,
        )
        if option:
            options.append(option)
 
    # ── Case 1: Multi-leg (transfer) journeys ─────────────────────────────────
    # Find pairs of routes that share a transfer waypoint
    transfer_options = await _find_transfer_journeys(
        db,
        origin_routes=origin_routes,
        dest_routes=dest_routes,
        origin_lat=origin_lat, origin_lng=origin_lng,
        destination_lat=destination_lat, destination_lng=destination_lng,
        origin_name=origin_name, destination_name=destination_name,
    )
    options.extend(transfer_options)
 
    # ── Sort and label ─────────────────────────────────────────────────────────
    options.sort(key=lambda o: o.total_duration_min)
    _apply_labels(options)
 
    # Cap at 5 options to avoid overwhelming the user
    return JourneySearchResponse(
        origin_name=origin_name,
        destination_name=destination_name,
        options=options[:5],
    )
 
 
async def _get_routes_near_point(
    db: AsyncSession,
    lat: float,
    lng: float,
    radius_m: int,
) -> list[dict]:
    """
    Find all active routes that have a waypoint within radius_m of (lat, lng).
    Returns dicts with route_id, waypoint info, and distance.
    """
    query = text("""
        SELECT
            w.id              AS waypoint_id,
            w.route_id        AS route_id,
            w.name            AS waypoint_name,
            w.sequence_order  AS sequence_order,
            w.is_drop_zone    AS is_drop_zone,
            w.is_boarding_point AS is_boarding_point,
            w.zone_radius_m   AS zone_radius_m,
            w.landmark_hint   AS landmark_hint,
            ST_Y(w.geom::geometry) AS waypoint_lat,
            ST_X(w.geom::geometry) AS waypoint_lng,
            ST_Distance(
                w.geom::geography,
                ST_MakePoint(:lng, :lat)::geography
            ) AS distance_m,
            r.vehicle_type    AS vehicle_type,
            r.typical_fare_ngn AS fare_ngn,
            r.origin_name     AS route_origin,
            r.destination_name AS route_destination
        FROM waypoints w
        JOIN routes r ON r.id = w.route_id
        WHERE
            r.status = 'active'
            AND ST_DWithin(
                w.geom::geography,
                ST_MakePoint(:lng, :lat)::geography,
                :radius
            )
        ORDER BY distance_m ASC
    """)
 
    result = await db.execute(query, {"lat": lat, "lng": lng, "radius": radius_m})
    rows = result.mappings().all()
    return [dict(r) for r in rows]
 
 
async def _build_single_leg_journey(
    db: AsyncSession,
    route_id: UUID,
    origin_lat: float, origin_lng: float,
    destination_lat: float, destination_lng: float,
    origin_name: str, destination_name: str,
    board_info: dict,
    alight_info: dict,
) -> JourneyOption | None:
    """
    Build a journey for Cases 2 and 3:
    Walk to boarding point → Ride → (mid-route drop OR terminus) → Walk to dest
    """
    # Walk to boarding point
    walk_to_board_m = int(board_info["distance_m"])
    walk_to_board_min = _walk_duration(walk_to_board_m)
 
    # Ride distance — straight line between board and alight waypoints
    ride_dist_m = _haversine(
        board_info["waypoint_lat"], board_info["waypoint_lng"],
        alight_info["waypoint_lat"], alight_info["waypoint_lng"],
    )
    ride_min = max(2, int(ride_dist_m / AVG_VEHICLE_SPEED_MPS / 60))
 
    # Walk from alight point to destination
    walk_from_alight_m = int(alight_info["distance_m"])
    walk_from_alight_min = _walk_duration(walk_from_alight_m)
 
    total_min = walk_to_board_min + ride_min + walk_from_alight_min
    fare = board_info.get("fare_ngn") or 0
 
    # Is this a mid-route drop? (alight waypoint is not the final destination)
    is_mid_drop = not _is_near_terminus(alight_info)
    vehicle = board_info["vehicle_type"]
 
    legs: list[JourneyLeg] = []
 
    # Leg 1: Walk to boarding point (if not already there)
    if walk_to_board_m > 30:
        legs.append(JourneyLeg(
            type="walk",
            instruction=f"Walk to {board_info['waypoint_name']}",
            sub=f"{walk_to_board_m}m · about {walk_to_board_min} min",
            distance_m=walk_to_board_m,
            duration_min=walk_to_board_min,
            bearing=_bearing(origin_lat, origin_lng, board_info["waypoint_lat"], board_info["waypoint_lng"]),
            waypoint_lat=board_info["waypoint_lat"],
            waypoint_lng=board_info["waypoint_lng"],
        ))
 
    # Leg 2: Board the vehicle
    conductor_hint = _conductor_hint(vehicle, alight_info["waypoint_name"], is_mid_drop)
    legs.append(JourneyLeg(
        type="board",
        instruction=f"Board {str(vehicle).title()} at {board_info['waypoint_name']}",
        sub=board_info.get("landmark_hint") or f"Going toward {board_info['route_destination']}",
        vehicle_type=vehicle,
        route_id=route_id,
        board_at=board_info["waypoint_name"],
        alight_at=alight_info["waypoint_name"],
        fare_ngn=fare,
        conductor_hint=conductor_hint,
        bearing=_bearing(
            board_info["waypoint_lat"], board_info["waypoint_lng"],
            alight_info["waypoint_lat"], alight_info["waypoint_lng"],
        ),
        waypoint_lat=board_info["waypoint_lat"],
        waypoint_lng=board_info["waypoint_lng"],
    ))
 
    # Leg 3: Ride
    legs.append(JourneyLeg(
        type="ride",
        instruction="Riding — stay alert for your stop",
        sub=f"Drop at {alight_info['waypoint_name']}",
        duration_min=ride_min,
        vehicle_type=vehicle,
        is_mid_route_drop=is_mid_drop,
        drop_zone_name=alight_info["waypoint_name"] if alight_info["is_drop_zone"] else None,
        bearing=_bearing(
            board_info["waypoint_lat"], board_info["waypoint_lng"],
            alight_info["waypoint_lat"], alight_info["waypoint_lng"],
        ),
        waypoint_lat=alight_info["waypoint_lat"],
        waypoint_lng=alight_info["waypoint_lng"],
    ))
 
    # Leg 4: Walk from alight to destination
    if walk_from_alight_m > 30:
        legs.append(JourneyLeg(
            type="walk",
            instruction=f"You've dropped — walk to {destination_name}",
            sub=f"{walk_from_alight_m}m · about {walk_from_alight_min} min",
            distance_m=walk_from_alight_m,
            duration_min=walk_from_alight_min,
            bearing=_bearing(
                alight_info["waypoint_lat"], alight_info["waypoint_lng"],
                destination_lat, destination_lng,
            ),
            waypoint_lat=destination_lat,
            waypoint_lng=destination_lng,
        ))
 
    # Final leg
    legs.append(JourneyLeg(
        type="arrive",
        instruction=f"Arrived at {destination_name}",
        waypoint_lat=destination_lat,
        waypoint_lng=destination_lng,
    ))
 
    return JourneyOption(
        legs=legs,
        total_duration_min=total_min,
        total_fare_ngn=fare,
        transfers=0,
    )
 
 
async def _find_transfer_journeys(
    db: AsyncSession,
    origin_routes: list[dict],
    dest_routes: list[dict],
    origin_lat: float, origin_lng: float,
    destination_lat: float, destination_lng: float,
    origin_name: str, destination_name: str,
) -> list[JourneyOption]:
    """
    Case 1: Find two routes where:
      - Route A has a waypoint near the origin
      - Route B has a waypoint near the destination
      - Route A and Route B share a waypoint (the transfer point)
 
    We find shared transfer points using PostGIS proximity —
    two waypoints within 200m of each other count as a transfer.
    """
    options = []
    origin_route_ids = {r["route_id"] for r in origin_routes}
    dest_route_ids = {r["route_id"] for r in dest_routes}
 
    # Skip route pairs already covered by direct journeys
    for o_route_id in origin_route_ids:
        for d_route_id in dest_route_ids:
            if o_route_id == d_route_id:
                continue  # same route = direct journey, already handled
 
            transfer_point = await _find_transfer_point(db, o_route_id, d_route_id)
            if not transfer_point:
                continue
 
            board_info = next((r for r in origin_routes if r["route_id"] == o_route_id), None)
            alight_info = next((r for r in dest_routes if r["route_id"] == d_route_id), None)
 
            if not board_info or not alight_info:
                continue
 
            # Make sure sequence order is valid on both routes
            if board_info["sequence_order"] >= transfer_point["seq_a"]:
                continue
            if transfer_point["seq_b"] >= alight_info["sequence_order"]:
                continue
 
            option = await _build_transfer_journey(
                db,
                route_a_id=o_route_id, route_b_id=d_route_id,
                origin_lat=origin_lat, origin_lng=origin_lng,
                destination_lat=destination_lat, destination_lng=destination_lng,
                origin_name=origin_name, destination_name=destination_name,
                board_info=board_info,
                transfer=transfer_point,
                alight_info=alight_info,
            )
            if option:
                options.append(option)
 
    return options
 
 
async def _find_transfer_point(
    db: AsyncSession,
    route_a_id: UUID,
    route_b_id: UUID,
    proximity_m: int = 200,
) -> dict | None:
    """Find the closest pair of waypoints between two routes within proximity_m"""
    query = text("""
        SELECT
            wa.name         AS name_a,
            wb.name         AS name_b,
            wa.sequence_order AS seq_a,
            wb.sequence_order AS seq_b,
            ST_Y(wa.geom::geometry) AS lat,
            ST_X(wa.geom::geometry) AS lng,
            ST_Distance(wa.geom::geography, wb.geom::geography) AS dist
        FROM waypoints wa
        JOIN waypoints wb ON wa.route_id != wb.route_id
        WHERE
            wa.route_id = :route_a
            AND wb.route_id = :route_b
            AND ST_DWithin(wa.geom::geography, wb.geom::geography, :proximity)
        ORDER BY dist ASC
        LIMIT 1
    """)
 
    result = await db.execute(query, {
        "route_a": route_a_id,
        "route_b": route_b_id,
        "proximity": proximity_m,
    })
    row = result.mappings().first()
    return dict(row) if row else None
 
 
async def _build_transfer_journey(
    db: AsyncSession,
    route_a_id: UUID, route_b_id: UUID,
    origin_lat: float, origin_lng: float,
    destination_lat: float, destination_lng: float,
    origin_name: str, destination_name: str,
    board_info: dict,
    transfer: dict,
    alight_info: dict,
) -> JourneyOption | None:
    walk_to_board_m = int(board_info["distance_m"])
    ride_a_dist = _haversine(
        board_info["waypoint_lat"], board_info["waypoint_lng"],
        transfer["lat"], transfer["lng"],
    )
    ride_b_dist = _haversine(
        transfer["lat"], transfer["lng"],
        alight_info["waypoint_lat"], alight_info["waypoint_lng"],
    )
    walk_from_alight_m = int(alight_info["distance_m"])
 
    total_min = (
        _walk_duration(walk_to_board_m)
        + int(ride_a_dist / AVG_VEHICLE_SPEED_MPS / 60)
        + 3  # transfer wait time
        + int(ride_b_dist / AVG_VEHICLE_SPEED_MPS / 60)
        + _walk_duration(walk_from_alight_m)
    )
    fare = (board_info.get("fare_ngn") or 0) + (alight_info.get("fare_ngn") or 0)
    vehicle_a = board_info["vehicle_type"]
    vehicle_b = alight_info["vehicle_type"]
 
    legs: list[JourneyLeg] = []
 
    if walk_to_board_m > 30:
        legs.append(JourneyLeg(
            type="walk",
            instruction=f"Walk to {board_info['waypoint_name']}",
            sub=f"{walk_to_board_m}m",
            distance_m=walk_to_board_m,
            bearing=_bearing(origin_lat, origin_lng, board_info["waypoint_lat"], board_info["waypoint_lng"]),
            waypoint_lat=board_info["waypoint_lat"],
            waypoint_lng=board_info["waypoint_lng"],
        ))
 
    legs.append(JourneyLeg(
        type="board",
        instruction=f"Board {str(vehicle_a).title()} at {board_info['waypoint_name']}",
        sub=f"Ride to {transfer['name_a']}",
        vehicle_type=vehicle_a,
        route_id=route_a_id,
        board_at=board_info["waypoint_name"],
        alight_at=transfer["name_a"],
        fare_ngn=board_info.get("fare_ngn") or 0,
        conductor_hint=_conductor_hint(vehicle_a, transfer["name_a"], True),
        waypoint_lat=board_info["waypoint_lat"],
        waypoint_lng=board_info["waypoint_lng"],
    ))
 
    legs.append(JourneyLeg(
        type="ride",
        instruction=f"Riding to transfer at {transfer['name_a']}",
        duration_min=int(ride_a_dist / AVG_VEHICLE_SPEED_MPS / 60),
        vehicle_type=vehicle_a,
        waypoint_lat=transfer["lat"],
        waypoint_lng=transfer["lng"],
    ))
 
    legs.append(JourneyLeg(
        type="board",
        instruction=f"Transfer — board {str(vehicle_b).title()} at {transfer['name_b']}",
        sub=f"Going toward {alight_info['waypoint_name']}",
        vehicle_type=vehicle_b,
        route_id=route_b_id,
        board_at=transfer["name_b"],
        alight_at=alight_info["waypoint_name"],
        fare_ngn=alight_info.get("fare_ngn") or 0,
        conductor_hint=_conductor_hint(vehicle_b, alight_info["waypoint_name"], False),
        waypoint_lat=transfer["lat"],
        waypoint_lng=transfer["lng"],
    ))
 
    legs.append(JourneyLeg(
        type="ride",
        instruction="Riding — watch for your stop",
        sub=f"Drop at {alight_info['waypoint_name']}",
        duration_min=int(ride_b_dist / AVG_VEHICLE_SPEED_MPS / 60),
        vehicle_type=vehicle_b,
        waypoint_lat=alight_info["waypoint_lat"],
        waypoint_lng=alight_info["waypoint_lng"],
    ))
 
    if walk_from_alight_m > 30:
        legs.append(JourneyLeg(
            type="walk",
            instruction=f"Walk to {destination_name}",
            sub=f"{walk_from_alight_m}m",
            distance_m=walk_from_alight_m,
            bearing=_bearing(
                alight_info["waypoint_lat"], alight_info["waypoint_lng"],
                destination_lat, destination_lng,
            ),
            waypoint_lat=destination_lat,
            waypoint_lng=destination_lng,
        ))
 
    legs.append(JourneyLeg(
        type="arrive",
        instruction=f"Arrived at {destination_name}",
        waypoint_lat=destination_lat,
        waypoint_lng=destination_lng,
    ))
 
    return JourneyOption(
        legs=legs,
        total_duration_min=total_min,
        total_fare_ngn=fare,
        transfers=1,
    )
 
 
# ── Helpers ────────────────────────────────────────────────────────────────────
 
def _haversine(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Straight-line distance in meters between two GPS coordinates"""
    R = 6_371_000
    φ1, φ2 = math.radians(lat1), math.radians(lat2)
    Δφ = math.radians(lat2 - lat1)
    Δλ = math.radians(lng2 - lng1)
    a = math.sin(Δφ / 2) ** 2 + math.cos(φ1) * math.cos(φ2) * math.sin(Δλ / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
 
 
def _bearing(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compass bearing in degrees from point 1 to point 2"""
    φ1, φ2 = math.radians(lat1), math.radians(lat2)
    Δλ = math.radians(lng2 - lng1)
    x = math.sin(Δλ) * math.cos(φ2)
    y = math.cos(φ1) * math.sin(φ2) - math.sin(φ1) * math.cos(φ2) * math.cos(Δλ)
    return (math.degrees(math.atan2(x, y)) + 360) % 360
 
 
def _walk_duration(distance_m: float) -> int:
    return max(1, int(distance_m / WALK_SPEED_MPS / 60))
 
 
def _is_near_terminus(alight_info: dict) -> bool:
    """Heuristic: if the alighting sequence order is the last known stop, it's a terminus"""
    # In a full implementation, compare against max(sequence_order) for the route
    return False  # Conservative — always treat as potential mid-drop
 
 
def _conductor_hint(vehicle: str, stop_name: str, is_mid_drop: bool) -> str:
    """Generate what to say to the driver/conductor"""
    if vehicle == VehicleType.okada:
        return f'Tell rider: "{stop_name}"'
    if vehicle == VehicleType.keke:
        return f'Tell driver: "{stop_name}"'
    if is_mid_drop:
        return f'Tell conductor: "{stop_name}" — you\'re dropping before the terminus'
    return f'Tell conductor: "{stop_name}"'
 
 
def _apply_labels(options: list[JourneyOption]) -> None:
    """Tag fastest, cheapest, fewest transfers"""
    if not options:
        return
    options[0].label = "Fastest"
    cheapest = min(options, key=lambda o: o.total_fare_ngn)
    if cheapest != options[0]:
        cheapest.label = "Cheapest"
    no_transfer = [o for o in options if o.transfers == 0]
    if no_transfer and no_transfer[0] != options[0]:
        no_transfer[0].label = "Direct"