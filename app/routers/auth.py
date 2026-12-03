"""
Auth Router
POST /api/v1/auth/request-otp  — send OTP to phone number
POST /api/v1/auth/verify-otp   — verify OTP, return JWT
POST /api/v1/auth/me           — get current user info
"""
 
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, and_
from app.db.session import get_db
from app.models.models import User
from app.models.auth import OTPCode
from app.schemas.auth import RequestOTPSchema, VerifyOTPSchema, AuthResponse
from app.services.sms import generate_otp, send_otp_sms
from app.services.auth import create_access_token, get_current_user
from app.config import get_settings
 
settings = get_settings()
router = APIRouter(prefix="/auth", tags=["auth"])
 
 
@router.post("/request-otp", status_code=200)
async def request_otp(
    body: RequestOTPSchema,
    db: AsyncSession = Depends(get_db),
):
    """
    Send a 6-digit OTP to the given phone number.
    Creates the user if they don't exist yet.
    Rate limiting: only one active OTP per phone at a time.
    """
    phone = body.phone
 
    # Invalidate any existing unused OTPs for this phone
    await db.execute(
        update(OTPCode)
        .where(and_(OTPCode.phone == phone, OTPCode.used == False))
        .values(used=True)
    )
 
    # Generate new OTP
    code = generate_otp()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.otp_expire_minutes)
 
    otp = OTPCode(phone=phone, code=code, expires_at=expires_at)
    db.add(otp)
    await db.commit()
 
    # Send SMS
    sent = await send_otp_sms(phone, code)
    if not sent:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Failed to send SMS — please try again",
        )
 
    return {
        "message": f"OTP sent to {phone[:7]}***{phone[-2:]}",
        "expires_in_minutes": settings.otp_expire_minutes,
    }
 
 
@router.post("/verify-otp", response_model=AuthResponse)
async def verify_otp(
    body: VerifyOTPSchema,
    db: AsyncSession = Depends(get_db),
):
    """
    Verify the OTP and return a JWT token.
    Creates the user account if this is their first login.
    """
    phone = body.phone
    now = datetime.now(timezone.utc)
 
    # Find valid OTP
    result = await db.execute(
        select(OTPCode).where(
            and_(
                OTPCode.phone == phone,
                OTPCode.code == body.code,
                OTPCode.used == False,
                OTPCode.expires_at > now,
            )
        ).order_by(OTPCode.created_at.desc()).limit(1)
    )
    otp = result.scalar_one_or_none()
 
    if not otp:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OTP",
        )
 
    # Mark OTP as used
    otp.used = True
 
    # Get or create user
    result = await db.execute(select(User).where(User.phone == phone))
    user = result.scalar_one_or_none()
    is_new_user = False
 
    if not user:
        is_new_user = True
        user = User(
            phone=phone,
            display_name=body.display_name,
            device_id=f"phone_{phone}",  # phone is the identity now
        )
        db.add(user)
 
    elif body.display_name and not user.display_name:
        user.display_name = body.display_name
 
    await db.commit()
    await db.refresh(user)
 
    # Create JWT
    token = create_access_token(user.id, phone)
 
    return AuthResponse(
        access_token=token,
        user_id=str(user.id),
        phone=phone,
        display_name=user.display_name,
        is_new_user=is_new_user,
    )
 
 
@router.get("/me")
async def get_me(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get current authenticated user's profile."""
    result = await db.execute(
        select(User).where(User.id == current_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
 
    return {
        "id": str(user.id),
        "phone": user.phone,
        "display_name": user.display_name,
        "contribution_count": user.contribution_count,
        "verification_count": user.verification_count,
        "created_at": user.created_at,
    }