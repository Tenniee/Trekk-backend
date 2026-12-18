from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional

from app.db.session import get_db
from app.services import drops as drop_service

router = APIRouter(prefix="/drops", tags=["drops"])


class DropReport(BaseModel):
    waypoint_id: UUID                        # JourneyLeg.stop_id from the ride leg
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    accuracy_m: float = Field(..., ge=0)     # from the phone's GPS reading
    device_id: str = Field(..., min_length=10, max_length=64)   # random id kept on the phone


class DropResult(BaseModel):
    recorded: bool
    applied: bool                            # true once enough phones agree and the stop moved
    devices: int
    reason: Optional[str] = None


@router.post("/", response_model=DropResult)
async def report_drop(body: DropReport, db: AsyncSession = Depends(get_db)):
    """
    A passenger confirms where they actually got down. No login needed.
    One report never moves a stop: several different phones must agree.
    """
    try:
        result = await drop_service.record_drop(
            db, body.waypoint_id, body.lat, body.lng, body.accuracy_m, body.device_id)
    except drop_service.StopNotFound:
        raise HTTPException(status_code=404, detail="Stop not found")
    return DropResult(**result)