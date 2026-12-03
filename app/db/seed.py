"""
Seed the database with real Lagos routes to bootstrap the app.
Run with: python -m app.db.seed
 
These are real routes based on common Lagos journeys around Ikeja.
"""
 
import asyncio
from app.db.session import AsyncSessionLocal, engine, Base
from app.models.models import Route, Waypoint, RouteStatus, VehicleType
from geoalchemy2.functions import ST_MakePoint, ST_SetSRID
 
 
ROUTES = [
    {
        "vehicle_type": VehicleType.danfo,
        "status": RouteStatus.active,
        "origin_name": "Fagba Junction",
        "destination_name": "Ikeja Along",
        "origin_lat": 6.6175, "origin_lng": 3.3483,
        "destination_lat": 6.6050, "destination_lng": 3.3517,
        "typical_fare_ngn": 200,
        "notes": "Frequent danfo. More common in mornings.",
        "waypoints": [
            {"name": "Fagba Junction", "lat": 6.6175, "lng": 3.3483, "order": 0, "boarding": True},
            {"name": "Fagba Bus Stop", "lat": 6.6155, "lng": 3.3490, "order": 1, "boarding": True},
            {"name": "Ogba Roundabout", "lat": 6.6120, "lng": 3.3498, "order": 2, "drop": True, "boarding": True},
            {"name": "College Road Junction", "lat": 6.6095, "lng": 3.3505, "order": 3, "drop": True},
            {"name": "CMD Road Junction", "lat": 6.6072, "lng": 3.3510, "order": 4, "drop": True, "hint": "Near Zenith Bank"},
            {"name": "Ikeja Along", "lat": 6.6050, "lng": 3.3517, "order": 5, "drop": True, "boarding": True},
        ],
    },
    {
        "vehicle_type": VehicleType.danfo,
        "status": RouteStatus.active,
        "origin_name": "Ikeja Along",
        "destination_name": "Computer Village",
        "origin_lat": 6.6050, "origin_lng": 3.3517,
        "destination_lat": 6.6003, "destination_lng": 3.3478,
        "typical_fare_ngn": 150,
        "notes": "Connects Ikeja Along to Computer Village / Obafemi Awolowo Way.",
        "waypoints": [
            {"name": "Ikeja Along Bus Stop", "lat": 6.6050, "lng": 3.3517, "order": 0, "boarding": True},
            {"name": "Salvation Road", "lat": 6.6035, "lng": 3.3508, "order": 1, "drop": True},
            {"name": "Obafemi Awolowo Way", "lat": 6.6018, "lng": 3.3492, "order": 2, "drop": True, "boarding": True},
            {"name": "Computer Village", "lat": 6.6003, "lng": 3.3478, "order": 3, "drop": True},
        ],
    },
    {
        "vehicle_type": VehicleType.keke,
        "status": RouteStatus.active,
        "origin_name": "Fagba Junction",
        "destination_name": "Ogba Market",
        "origin_lat": 6.6175, "origin_lng": 3.3483,
        "destination_lat": 6.6118, "destination_lng": 3.3502,
        "typical_fare_ngn": 150,
        "notes": "Keke zone — covers Fagba to Ogba corridor. Flag down anywhere.",
        "waypoints": [
            {"name": "Fagba Junction", "lat": 6.6175, "lng": 3.3483, "order": 0, "boarding": True},
            {"name": "Iju Road", "lat": 6.6158, "lng": 3.3488, "order": 1, "drop": True, "boarding": True},
            {"name": "Ogba Junction", "lat": 6.6132, "lng": 3.3496, "order": 2, "drop": True, "boarding": True},
            {"name": "Ogba Market", "lat": 6.6118, "lng": 3.3502, "order": 3, "drop": True},
        ],
    },
    {
        "vehicle_type": VehicleType.danfo,
        "status": RouteStatus.active,
        "origin_name": "Ojota",
        "destination_name": "Maryland",
        "origin_lat": 6.5960, "origin_lng": 3.3810,
        "destination_lat": 6.5710, "destination_lng": 3.3610,
        "typical_fare_ngn": 150,
        "notes": "Busy route. Watch for conductors shouting 'Maryland!'",
        "waypoints": [
            {"name": "Ojota Bus Stop", "lat": 6.5960, "lng": 3.3810, "order": 0, "boarding": True},
            {"name": "Ketu", "lat": 6.5880, "lng": 3.3760, "order": 1, "drop": True, "boarding": True},
            {"name": "Mile 12", "lat": 6.5820, "lng": 3.3710, "order": 2, "drop": True, "boarding": True},
            {"name": "Ikorodu Road / Anthony", "lat": 6.5760, "lng": 3.3660, "order": 3, "drop": True},
            {"name": "Maryland", "lat": 6.5710, "lng": 3.3610, "order": 4, "drop": True},
        ],
    },
    {
        "vehicle_type": VehicleType.danfo,
        "status": RouteStatus.active,
        "origin_name": "Ogba",
        "destination_name": "Ikeja City Mall",
        "origin_lat": 6.6118, "origin_lng": 3.3502,
        "destination_lat": 6.6012, "destination_lng": 3.3465,
        "typical_fare_ngn": 200,
        "notes": "Tell conductor 'Ikeja Mall' or 'CMD Road'.",
        "waypoints": [
            {"name": "Ogba Bus Stop", "lat": 6.6118, "lng": 3.3502, "order": 0, "boarding": True},
            {"name": "Ogba/Aguda", "lat": 6.6095, "lng": 3.3492, "order": 1, "drop": True},
            {"name": "CMD Road Junction", "lat": 6.6055, "lng": 3.3478, "order": 2, "drop": True, "hint": "Alight here for ShopRite / Ikeja City Mall"},
            {"name": "Ikeja City Mall", "lat": 6.6012, "lng": 3.3465, "order": 3, "drop": True},
        ],
    },
]
 
 
async def seed():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
 
    async with AsyncSessionLocal() as db:
        for r in ROUTES:
            route = Route(
                vehicle_type=r["vehicle_type"],
                status=r["status"],
                origin_name=r["origin_name"],
                destination_name=r["destination_name"],
                origin_geom=ST_SetSRID(ST_MakePoint(r["origin_lng"], r["origin_lat"]), 4326),
                destination_geom=ST_SetSRID(ST_MakePoint(r["destination_lng"], r["destination_lat"]), 4326),
                typical_fare_ngn=r["typical_fare_ngn"],
                notes=r.get("notes"),
                verification_count=5,  # pre-verified seed data
            )
            db.add(route)
            await db.flush()
 
            for wp in r["waypoints"]:
                waypoint = Waypoint(
                    route_id=route.id,
                    name=wp["name"],
                    sequence_order=wp["order"],
                    geom=ST_SetSRID(ST_MakePoint(wp["lng"], wp["lat"]), 4326),
                    is_drop_zone=wp.get("drop", False),
                    is_boarding_point=wp.get("boarding", False),
                    landmark_hint=wp.get("hint"),
                    zone_radius_m=150,
                )
                db.add(waypoint)
 
        await db.commit()
        print(f"✅ Seeded {len(ROUTES)} routes")
 
 
if __name__ == "__main__":
    asyncio.run(seed())