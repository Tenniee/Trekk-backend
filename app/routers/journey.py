from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_db
from app.schemas.schemas import JourneySearchRequest, JourneySearchResponse
from app.services.routing import find_journeys, debug_journey
 
router = APIRouter(prefix="/journey", tags=["journey"])
 
 
@router.post("/search", response_model=JourneySearchResponse)
async def search_journey(
    body: JourneySearchRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Core search endpoint.
    
    Given an origin and destination (lat/lng), returns up to 5 journey
    options covering all 3 cases:
      - Case 1: Multi-leg with transfer
      - Case 2: Direct to destination terminus  
      - Case 3: Mid-route drop at a zone
    
    Each option includes ordered legs with:
      - Navigation bearings for the compass
      - Conductor hints (what to tell the driver)
      - Drop zone alerts for mid-route drops
    """
    return await find_journeys(
        db,
        origin_lat=body.origin_lat,
        origin_lng=body.origin_lng,
        destination_lat=body.destination_lat,
        destination_lng=body.destination_lng,
        origin_name=body.origin_name or "Your location",
        destination_name=body.destination_name or "Destination",
    )

@router.post("/search/debug")
async def search_journey_debug(
    body: JourneySearchRequest,
    db: AsyncSession = Depends(get_db),
):
    """TEMPORARY: explains why a search returns no options. Remove when done."""
    return await debug_journey(
        db,
        origin_lat=body.origin_lat,
        origin_lng=body.origin_lng,
        destination_lat=body.destination_lat,
        destination_lng=body.destination_lng,
    )
 
@router.get("/search", response_model=JourneySearchResponse)
async def search_journey_get(
    origin_lat: float = Query(...),
    origin_lng: float = Query(...),
    destination_lat: float = Query(...),
    destination_lng: float = Query(...),
    origin_name: str = Query(default="Your location"),
    destination_name: str = Query(default="Destination"),
    db: AsyncSession = Depends(get_db),
):
    """GET version of journey search — useful for quick testing in browser"""
    return await find_journeys(
        db,
        origin_lat=origin_lat,
        origin_lng=origin_lng,
        destination_lat=destination_lat,
        destination_lng=destination_lng,
        origin_name=origin_name,
        destination_name=destination_name,
    )