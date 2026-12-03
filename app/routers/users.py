from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.db.session import get_db
from app.schemas.schemas import UserCreate, UserOut
from app.models.models import User
 
router = APIRouter(prefix="/users", tags=["users"])
 
 
@router.post("/", response_model=UserOut, status_code=201)
async def register_user(body: UserCreate, db: AsyncSession = Depends(get_db)):
    """
    Register a user by device ID.
    Called automatically when the app first launches.
    No email/password needed — device ID is the identity.
    """
    existing = await db.execute(select(User).where(User.device_id == body.device_id))
    user = existing.scalar_one_or_none()
    if user:
        return user  # idempotent — return existing user
 
    user = User(device_id=body.device_id, display_name=body.display_name)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user
 
 
@router.get("/{device_id}", response_model=UserOut)
async def get_user(device_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.device_id == device_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user