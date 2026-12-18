"""
Landmarks: a well-known place near a stop ("near Total filling station"),
fetched from Google once per Location and saved, so nobody has to type them
and Google is not called again for the same stop.

Uses Places API (New) "Nearby Search" from the SERVER, so it needs its own key
(GOOGLE_PLACES_SERVER_KEY). Do not reuse the browser key: that one is locked to
website referrers and Google will reject server calls made with it.

landmark_description on a Location means:
    None -> never checked        ""  -> checked, nothing found        text -> the landmark
"""

import asyncio
import logging
from uuid import UUID

import httpx
from sqlalchemy import text

from app.config import get_settings

log = logging.getLogger(__name__)
settings = get_settings()

NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby"
SEARCH_RADIUS_M = 120
# Things people actually recognise on a Lagos street, most useful first.
LANDMARK_TYPES = [
    "bank", "gas_station", "church", "mosque", "shopping_mall", "supermarket",
    "hospital", "pharmacy", "school", "university", "restaurant", "hotel",
]
TIMEOUT_S = 3.0
MAX_FILLS_PER_SEARCH = 12   # caps Google calls triggered by one journey search


async def fetch_landmark(client: httpx.AsyncClient, lat: float, lng: float) -> str | None:
    """Name of the nearest recognisable place, or None. Never raises."""
    key = getattr(settings, "google_places_server_key", "")
    if not key:
        return None
    try:
        res = await client.post(
            NEARBY_URL,
            headers={
                "X-Goog-Api-Key": key,
                "X-Goog-FieldMask": "places.displayName",
                "Content-Type": "application/json",
            },
            json={
                "includedTypes": LANDMARK_TYPES,
                "maxResultCount": 5,
                "rankPreference": "DISTANCE",
                "locationRestriction": {"circle": {
                    "center": {"latitude": lat, "longitude": lng},
                    "radius": float(SEARCH_RADIUS_M),
                }},
            },
            timeout=TIMEOUT_S,
        )
        if res.status_code != 200:
            log.warning("landmark lookup failed: %s %s", res.status_code, res.text[:200])
            return None
        places = res.json().get("places") or []
        for p in places:
            name = (p.get("displayName") or {}).get("text")
            if name:
                return name
        return ""            # looked, found nothing: remember that
    except Exception as e:     # network, timeout, bad JSON: never break a journey search
        log.warning("landmark lookup error: %s", e)
        return None


async def fill_landmarks(db, stops: list[dict]) -> None:
    """
    Fill stop["landmark"] in place for stops whose Location has never been
    checked, and save results on the Location. Safe to call on every search.
    """
    todo: dict[UUID, dict] = {}
    for s in stops:
        if s.get("location_id") is not None and s.get("landmark") is None:
            todo.setdefault(s["location_id"], s)
    if not todo:
        return
    todo = dict(list(todo.items())[:MAX_FILLS_PER_SEARCH])

    async with httpx.AsyncClient() as client:
        found = await asyncio.gather(*[
            fetch_landmark(client, s["lat"], s["lng"]) for s in todo.values()
        ])

    for (loc_id, _), name in zip(todo.items(), found):
        if name is None:     # lookup failed: try again next time
            continue
        await db.execute(
            text("UPDATE locations SET landmark_description = :n WHERE id = :id"),
            {"n": name, "id": loc_id},
        )
    await db.commit()
    for s in stops:
        for (loc_id, _), name in zip(todo.items(), found):
            if s.get("location_id") == loc_id and name is not None:
                s["landmark"] = name