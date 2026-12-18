"""
Learning where people really get down.

A passenger taps "I've got down here" and their phone reports where it is.
One report means nothing (bad GPS, someone walked off first), so a stop's
position only moves when several DIFFERENT phones agree. The original pin is
never overwritten: the learned position sits beside it and can be reset.

Rules (all tunable below):
  - GPS accuracy must be good (<= 60 m), otherwise the report is ignored
  - the report must be within 1.5 km of the stop's original pin
  - one report per phone per stop per 12 hours
  - one vote per phone (its latest report), recent reports only
  - at least 3 different phones must agree, within 150 m of their median
  - the stop never moves more than 800 m from the original pin on its own;
    bigger moves are kept for a human to look at
"""

import math
import uuid
from statistics import median
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

MAX_ACCURACY_M = 60
MAX_DISTANCE_FROM_PIN_M = 1500
COOLDOWN_HOURS = 12
LOOKBACK_DAYS = 180
MIN_DEVICES = 3
CLUSTER_RADIUS_M = 150
MAX_SHIFT_M = 800


class StopNotFound(Exception):
    pass


def haversine(lat1, lng1, lat2, lng2) -> float:
    R = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def consensus(reports: list[tuple]) -> tuple | None:
    """
    reports: [(device_id, lat, lng), ...] oldest first.
    Returns (lat, lng, devices_agreeing) or None if there isn't enough agreement.
    """
    latest = {}                                   # one vote per phone: its latest report
    for device, lat, lng in reports:
        latest[device] = (lat, lng)
    if len(latest) < MIN_DEVICES:
        return None

    mid = (median(p[0] for p in latest.values()), median(p[1] for p in latest.values()))
    agreeing = [p for p in latest.values() if haversine(*mid, *p) <= CLUSTER_RADIUS_M]
    if len(agreeing) < MIN_DEVICES:
        return None
    return (median(p[0] for p in agreeing), median(p[1] for p in agreeing), len(agreeing))


async def record_drop(
    db: AsyncSession, waypoint_id: UUID, lat: float, lng: float,
    accuracy_m: float, device_id: str,
) -> dict:
    row = (await db.execute(text("""
        SELECT ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng
        FROM waypoints WHERE id = :id
    """), {"id": waypoint_id})).mappings().first()
    if not row:
        raise StopNotFound()

    def ignored(reason: str) -> dict:
        return {"recorded": False, "applied": False, "reason": reason, "devices": 0}

    if accuracy_m > MAX_ACCURACY_M:
        return ignored("GPS was not accurate enough")
    if haversine(row["lat"], row["lng"], lat, lng) > MAX_DISTANCE_FROM_PIN_M:
        return ignored("Too far from this stop")

    recent = (await db.execute(text("""
        SELECT 1 FROM drop_observations
        WHERE waypoint_id = :w AND device_id = :d
          AND created_at > (now() AT TIME ZONE 'utc') - make_interval(hours => :h)
        LIMIT 1
    """), {"w": waypoint_id, "d": device_id, "h": COOLDOWN_HOURS})).first()
    if recent:
        return ignored("Already recorded from this phone")

    await db.execute(text("""
        INSERT INTO drop_observations (id, waypoint_id, device_id, geom, accuracy_m)
        VALUES (:id, :w, :d, ST_SetSRID(ST_MakePoint(:lng, :lat), 4326), :acc)
    """), {"id": uuid.uuid4(), "w": waypoint_id, "d": device_id,
           "lng": lng, "lat": lat, "acc": accuracy_m})

    rows = (await db.execute(text("""
        SELECT device_id, ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng
        FROM drop_observations
        WHERE waypoint_id = :w
          AND created_at > (now() AT TIME ZONE 'utc') - make_interval(days => :days)
        ORDER BY created_at
    """), {"w": waypoint_id, "days": LOOKBACK_DAYS})).all()

    agreed = consensus([(r[0], r[1], r[2]) for r in rows])
    applied, reason, devices = False, None, len({r[0] for r in rows})
    if agreed:
        new_lat, new_lng, devices = agreed
        if haversine(row["lat"], row["lng"], new_lat, new_lng) <= MAX_SHIFT_M:
            await db.execute(text("""
                UPDATE waypoints
                SET observed_geom = ST_SetSRID(ST_MakePoint(:lng, :lat), 4326),
                    observation_count = :n
                WHERE id = :id
            """), {"lng": new_lng, "lat": new_lat, "n": devices, "id": waypoint_id})
            applied = True
        else:
            reason = "Moved too far from the original pin; waiting for review"

    await db.commit()
    return {"recorded": True, "applied": applied, "reason": reason, "devices": devices}