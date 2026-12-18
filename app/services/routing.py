"""
TrekkNG Routing Engine
======================
Finds journeys between two coordinates by chaining community routes.

Think of the data as a graph:
  - riding a route moves you FORWARD along its stops (one route = one direction)
  - you can change routes where two stops are at the same Location, or a short walk apart

The search is best-first (Dijkstra's idea): always extend the partial journey
that has taken the least time so far, so finished journeys come out fastest first.

So route A->B + route B->C + route C->D gives one journey A->D, with a walk
between routes whenever the stops aren't in exactly the same place.
"""

import heapq
import math
from collections import defaultdict
from dataclasses import dataclass
from itertools import count

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from app.models.models import VehicleType
from app.schemas.schemas import (
    JourneyLeg, JourneyOption, JourneySearchResponse
)
from app.config import get_settings
from app.services.landmarks import fill_landmarks

settings = get_settings()

WALK_SPEED_MPS = 1.2          # ~4.3 km/h, realistic Lagos pedestrian speed
AVG_VEHICLE_SPEED_MPS = 5.5   # ~20 km/h, accounting for Lagos traffic
MAX_RIDES = 5                 # up to 4 transfers
TRANSFER_RADIUS_M = 200       # how far someone will walk to change vehicles
TRANSFER_WAIT_MIN = 3
MAX_OPTIONS = 5
VISITS_PER_STATE = 3          # keeps a few alternatives while stopping the search exploding
MIN_WALK_LEG_M = 30           # shorter gaps are treated as "already there"

# If nothing is found within the normal radii we try again with these, and tell
# the passenger it is a longer walk, rather than answering "no route".
EXTENDED_BOARDING_M = 1200
EXTENDED_WALKING_M = 1500
LONG_WALK_M = 500             # a single walk longer than this gets a warning


@dataclass(frozen=True)
class Ride:
    """One vehicle: board at stops[board], get down at stops[alight]."""
    stops: tuple          # all stops of the route, in order
    board: int
    alight: int

    @property
    def start(self) -> dict:
        return self.stops[self.board]

    @property
    def end(self) -> dict:
        return self.stops[self.alight]


async def find_journeys(
    db: AsyncSession,
    origin_lat: float,
    origin_lng: float,
    destination_lat: float,
    destination_lng: float,
    origin_name: str = "Your location",
    destination_name: str = "Destination",
) -> JourneySearchResponse:

    routes = await _load_active_routes(db)
    origin = (origin_lat, origin_lng)
    destination = (destination_lat, destination_lng)

    chains = _search(
        routes, origin, destination,
        settings.boarding_radius_m,
        settings.walking_radius_m,
    )
    if not chains:
        chains = _search(
            routes, origin, destination,
            max(settings.boarding_radius_m, EXTENDED_BOARDING_M),
            max(settings.walking_radius_m, EXTENDED_WALKING_M),
        )

    await _add_landmarks(db, chains)
    options = [_build_journey(rides, origin, destination, destination_name) for rides in chains]
    options.sort(key=lambda o: o.total_duration_min)
    _apply_labels(options)
    for o in options:
        _apply_warning(o)

    return JourneySearchResponse(
        origin_name=origin_name,
        destination_name=destination_name,
        options=options,
    )


async def _add_landmarks(db: AsyncSession, chains: list) -> None:
    """Fill in a nearby landmark for every stop the passenger will see. Never fails the search."""
    try:
        stops = []
        for rides in chains:
            for ride in rides:
                stops.extend([ride.start, ride.end])
        await fill_landmarks(db, stops)
    except Exception:
        await db.rollback()


def _landmark(stop: dict):
    return stop.get("landmark") or None      # "" means "checked, nothing found"


# ── Data ───────────────────────────────────────────────────────────────────────

async def _load_active_routes(db: AsyncSession) -> dict:
    """{route_id: (stop, stop, ...)} for every active route, using one query."""
    result = await db.execute(text("""
        SELECT
            w.id AS waypoint_id,
            w.route_id, w.location_id, w.name, w.is_drop_zone,
            w.is_boarding_point, w.landmark_hint,
            l.landmark_description AS landmark,
            -- the position learned from passengers wins over the original pin
            ST_Y(COALESCE(w.observed_geom, w.geom)::geometry) AS lat,
            ST_X(COALESCE(w.observed_geom, w.geom)::geometry) AS lng,
            r.vehicle_type::text AS vehicle_type,
            r.typical_fare_ngn   AS fare_ngn,
            r.destination_name   AS route_destination
        FROM waypoints w
        JOIN routes r ON r.id = w.route_id
        LEFT JOIN locations l ON l.id = w.location_id
        WHERE r.status = 'active'
        ORDER BY w.route_id, w.sequence_order
    """))
    routes = defaultdict(list)
    for row in result.mappings().all():
        routes[row["route_id"]].append(dict(row))
    return {rid: _fix_termini(stops) for rid, stops in routes.items()}


def _fix_termini(stops: list) -> tuple:
    """
    The first stop of a route is always somewhere you can board and the last is
    always somewhere you can get down, even if nobody flagged those waypoints.
    Without this, a route whose terminus isn't marked as a drop zone can never
    be the end of a ride or be chained onto the next route.
    """
    if stops:
        stops[0]["is_boarding_point"] = True
        stops[-1]["is_drop_zone"] = True
    return tuple(stops)


def _distance(a: dict, b: dict) -> float:
    return _haversine(a["lat"], a["lng"], b["lat"], b["lng"])


def _build_transfer_index(routes: dict):
    """
    Returns a function: stop -> [(route_id, stop_index, walk_m)] you can change to.
    Stops are bucketed into a coarse grid so we only compare neighbours.
    Same-Location stops are always allowed, and their REAL walking distance is
    used (so search cost matches what the user is shown).
    """
    cell = 0.003  # degrees, about 330 m: bigger than the transfer radius
    grid, by_location = defaultdict(list), defaultdict(list)
    for rid, stops in routes.items():
        for i, s in enumerate(stops):
            if not s["is_boarding_point"] or i == len(stops) - 1:
                continue  # you can't start a ride here
            grid[(math.floor(s["lat"] / cell), math.floor(s["lng"] / cell))].append((rid, i))
            if s["location_id"] is not None:
                by_location[s["location_id"]].append((rid, i))

    cache = {}

    def neighbours(stop: dict):
        key = (stop["route_id"], stop["lat"], stop["lng"])
        if key in cache:
            return cache[key]
        found = {}
        if stop["location_id"] is not None:
            for rid, i in by_location.get(stop["location_id"], []):
                found[(rid, i)] = _distance(stop, routes[rid][i])
        x, y = math.floor(stop["lat"] / cell), math.floor(stop["lng"] / cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for rid, i in grid.get((x + dx, y + dy), []):
                    if (rid, i) in found:
                        continue
                    walk = _distance(stop, routes[rid][i])
                    if walk <= TRANSFER_RADIUS_M:
                        found[(rid, i)] = walk
        result = [(rid, i, walk) for (rid, i), walk in found.items()]
        cache[key] = result
        return result

    return neighbours


# ── Search ─────────────────────────────────────────────────────────────────────

def _search(routes: dict, origin: tuple, destination: tuple,
            boarding_radius: float, walking_radius: float) -> list:
    """Returns up to MAX_OPTIONS journeys, each a list of Ride, fastest first."""
    neighbours = _build_transfer_index(routes)
    tie = count()                    # stops heapq from ever comparing dicts
    queue = []                       # (minutes, tie, finished, payload)

    # Cumulative metres along each route, so ride distance is a subtraction
    cumulative = {}
    for rid, stops in routes.items():
        acc, total = [0.0], 0.0
        for a, b in zip(stops, stops[1:]):
            total += _distance(a, b)
            acc.append(total)
        cumulative[rid] = acc

    # Start: every place we can walk to and board
    for rid, stops in routes.items():
        for i, s in enumerate(stops[:-1]):
            walk = _haversine(*origin, s["lat"], s["lng"])
            if s["is_boarding_point"] and walk <= boarding_radius:
                heapq.heappush(queue, (walk / WALK_SPEED_MPS / 60, next(tie), False, ([], rid, i)))

    visits = defaultdict(int)
    results, seen = [], []

    while queue and len(results) < MAX_OPTIONS:
        minutes, _, finished, payload = heapq.heappop(queue)

        if finished:
            used = {r.start["route_id"] for r in payload}
            # Skip journeys that are just a faster one with extra vehicles added
            if not any(earlier <= used for earlier in seen):
                seen.append(used)
                results.append(payload)
            continue

        rides, rid, board = payload
        state = (rid, board, len(rides))
        if visits[state] >= VISITS_PER_STATE:
            continue
        visits[state] += 1

        stops = routes[rid]
        cum = cumulative[rid]
        used = {r.start["route_id"] for r in rides} | {rid}
        for j in range(board + 1, len(stops)):       # forward only
            stop = stops[j]
            if not stop["is_drop_zone"]:
                continue
            ridden = cum[j] - cum[board]
            chain = rides + [Ride(stops, board, j)]
            arrived = minutes + ridden / AVG_VEHICLE_SPEED_MPS / 60

            # Can we finish here?
            walk = _haversine(stop["lat"], stop["lng"], *destination)
            if walk <= walking_radius:
                heapq.heappush(queue, (arrived + walk / WALK_SPEED_MPS / 60, next(tie), True, chain))

            # Can we change to another route here? (same spot OR a short walk away)
            if len(chain) < MAX_RIDES:
                for next_rid, i, hop in neighbours(stop):
                    if next_rid not in used:
                        cost = arrived + TRANSFER_WAIT_MIN + hop / WALK_SPEED_MPS / 60
                        heapq.heappush(queue, (cost, next(tie), False, (chain, next_rid, i)))

    return results


# ── Turning a chain of rides into legs ─────────────────────────────────────────

_COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]


def _compass_word(bearing: float) -> str:
    return _COMPASS[int((bearing + 22.5) // 45) % 8]


def _nice_metres(m: int) -> int:
    """Walking distances read better rounded: 123 -> 120, 87 -> 90."""
    return m if m < 30 else int(round(m / 10) * 10)


def _walk_leg(frm: tuple, to: tuple, target: str, landmark: str | None = None,
              change_vehicles: bool = False) -> JourneyLeg:
    metres = int(_haversine(*frm, *to))
    minutes = _walk_duration(metres)
    bearing = _bearing(*frm, *to)
    lead = "Change vehicles: walk" if change_vehicles else "Walk"
    sub = f"About {minutes} min"
    if landmark:
        sub += f" · look out for {landmark}"
    return JourneyLeg(
        type="walk",
        instruction=f"{lead} {_nice_metres(metres)}m {_compass_word(bearing)} to {target}",
        sub=sub,
        distance_m=metres,
        duration_min=minutes,
        landmark=landmark,
        bearing=bearing,
        waypoint_lat=to[0],
        waypoint_lng=to[1],
    )


def _apply_warning(option: JourneyOption) -> None:
    walks = [l for l in option.legs if l.type == "walk" and (l.distance_m or 0) > LONG_WALK_M]
    if walks:
        longest = max(walks, key=lambda l: l.distance_m)
        option.warning = (f"Longer walk than usual: about {longest.duration_min} min "
                          f"({_nice_metres(longest.distance_m)}m) on foot.")


def _build_journey(rides: list, origin: tuple, destination: tuple, destination_name: str) -> JourneyOption:
    """
    Total time is summed from exact (float) figures, the same ones the search
    used, and rounded once at the end. Individual legs show rounded minutes.
    """
    legs: list[JourneyLeg] = []
    total_min, total_fare = 0.0, 0
    here = origin

    for n, ride in enumerate(rides):
        start, end = ride.start, ride.end
        board_pt = (start["lat"], start["lng"])
        end_pt = (end["lat"], end["lng"])

        # Walk to the boarding stop (first ride) or to the next route's stop (transfer)
        walk_m = _haversine(*here, *board_pt)
        total_min += walk_m / WALK_SPEED_MPS / 60
        if walk_m > MIN_WALK_LEG_M:
            legs.append(_walk_leg(here, board_pt, start["name"], _landmark(start),
                                  change_vehicles=n > 0))

        if n > 0:
            total_min += TRANSFER_WAIT_MIN

        path = ride.stops[ride.board:ride.alight + 1]
        metres = sum(_distance(a, b) for a, b in zip(path, path[1:]))
        ride_exact = metres / AVG_VEHICLE_SPEED_MPS / 60
        ride_min = max(2, round(ride_exact))
        fare = start["fare_ngn"] or 0
        vehicle = start["vehicle_type"]
        mid_drop = ride.alight < len(ride.stops) - 1
        prefix = "Transfer: board" if n > 0 else "Board"

        legs.append(JourneyLeg(
            type="board",
            instruction=f"{prefix} {vehicle.title()} at {start['name']}",
            sub=(start["landmark_hint"]
                 or (f"Near {_landmark(start)}" if _landmark(start) else None)
                 or f"Going toward {start['route_destination']}"),
            landmark=_landmark(start),
            vehicle_type=vehicle,
            route_id=start["route_id"],
            board_at=start["name"],
            alight_at=end["name"],
            fare_ngn=fare,
            conductor_hint=_conductor_hint(vehicle, end["name"], mid_drop),
            bearing=_bearing(*board_pt, *end_pt),
            waypoint_lat=start["lat"],
            waypoint_lng=start["lng"],
        ))
        legs.append(JourneyLeg(
            type="ride",
            instruction="Riding, watch for your stop",
            sub=f"Drop at {end['name']}" + (f", near {_landmark(end)}" if _landmark(end) else ""),
            distance_m=int(metres),
            landmark=_landmark(end),
            duration_min=ride_min,
            vehicle_type=vehicle,
            is_mid_route_drop=mid_drop,
            stop_id=end.get("waypoint_id"),
            drop_zone_name=end["name"],
            bearing=_bearing(*board_pt, *end_pt),
            waypoint_lat=end["lat"],
            waypoint_lng=end["lng"],
        ))
        total_min += ride_exact
        total_fare += fare
        here = end_pt

    final_walk_m = _haversine(*here, *destination)
    total_min += final_walk_m / WALK_SPEED_MPS / 60
    if final_walk_m > MIN_WALK_LEG_M:
        legs.append(_walk_leg(here, destination, destination_name))

    legs.append(JourneyLeg(
        type="arrive",
        instruction=f"Arrived at {destination_name}",
        waypoint_lat=destination[0],
        waypoint_lng=destination[1],
    ))

    return JourneyOption(
        legs=legs,
        total_duration_min=max(1, round(total_min)),
        total_fare_ngn=total_fare,
        transfers=len(rides) - 1,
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


def _vehicle_is(vehicle, member) -> bool:
    """vehicle arrives from SQL as text; works whether VehicleType is a str Enum or a plain Enum."""
    return str(vehicle).lower() == str(getattr(member, "value", member)).lower()


def _conductor_hint(vehicle: str, stop_name: str, is_mid_drop: bool) -> str:
    """Generate what to say to the driver/conductor"""
    if _vehicle_is(vehicle, VehicleType.okada):
        return f'Tell rider: "{stop_name}"'
    if _vehicle_is(vehicle, VehicleType.keke):
        return f'Tell driver: "{stop_name}"'
    if is_mid_drop:
        return f'Tell conductor: "{stop_name}", you\'re dropping before the terminus'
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


# ── Diagnostics ────────────────────────────────────────────────────────────────

async def debug_journey(
    db: AsyncSession,
    origin_lat: float, origin_lng: float,
    destination_lat: float, destination_lng: float,
) -> dict:
    """Call this with the same coordinates as a search that returned no options."""
    routes = await _load_active_routes(db)
    active = await db.execute(text(
        "SELECT r.id, r.origin_name, r.destination_name, COUNT(w.id) AS n "
        "FROM routes r LEFT JOIN waypoints w ON w.route_id = r.id "
        "WHERE r.status = 'active' GROUP BY r.id, r.origin_name, r.destination_name"))
    no_waypoints = [
        f"{row['origin_name']} -> {row['destination_name']} ({row['id']})"
        for row in active.mappings().all() if row["n"] == 0
    ]
    report = _diagnose(
        routes, (origin_lat, origin_lng), (destination_lat, destination_lng),
        settings.boarding_radius_m, settings.walking_radius_m,
    )
    report["active_routes_with_NO_waypoints"] = no_waypoints
    return report


def _diagnose(routes: dict, origin: tuple, destination: tuple,
              boarding_radius: float, walking_radius: float) -> dict:
    def nearest(point, flag, n=5):
        rows = []
        for rid, stops in routes.items():
            for i, s in enumerate(stops):
                rows.append((round(_haversine(*point, s["lat"], s["lng"])), str(rid)[:8], i, s["name"], s[flag]))
        rows.sort()
        return [
            {"metres": m, "route": r, "stop_index": i, "name": nm, flag: ok}
            for m, r, i, nm, ok in rows[:n]
        ]

    # Closest usable hand-off between every ordered pair of routes
    links = []
    for ra, sa in routes.items():
        for rb, sb in routes.items():
            if ra == rb:
                continue
            best = None
            for i, a in enumerate(sa):
                if i == 0 or not a["is_drop_zone"]:
                    continue
                for k, b in enumerate(sb[:-1]):
                    if not b["is_boarding_point"]:
                        continue
                    same_loc = a["location_id"] is not None and a["location_id"] == b["location_id"]
                    d = _distance(a, b)
                    if best is None or d < best[0]:
                        best = (d, a["name"], b["name"], same_loc)
            if best and (best[0] <= 2000 or best[3]):
                links.append({
                    "from_route": str(ra)[:8], "to_route": str(rb)[:8],
                    "get_down_at": best[1], "board_at": best[2],
                    "metres_apart": round(best[0]),
                    "same_location_id": best[3],
                    "will_link": best[3] or best[0] <= TRANSFER_RADIUS_M,
                })
    links.sort(key=lambda l: l["metres_apart"])

    return {
        "settings": {"boarding_radius_m": boarding_radius, "walking_radius_m": walking_radius,
                     "transfer_radius_m": TRANSFER_RADIUS_M},
        "routes_loaded": {str(rid)[:8]: len(stops) for rid, stops in routes.items()},
        "nearest_boarding_stops_to_origin (need metres <= boarding_radius)": nearest(origin, "is_boarding_point"),
        "nearest_drop_stops_to_destination (need metres <= walking_radius)": nearest(destination, "is_drop_zone"),
        "route_to_route_links": links,
    }