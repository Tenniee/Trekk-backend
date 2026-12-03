"""
Termii SMS Service
Sends OTP codes via Termii's API.
Falls back to console logging in development when no API key is set.
"""
 
import httpx
import random
import string
from app.config import get_settings
 
settings = get_settings()
 
 
def generate_otp() -> str:
    """Generate a random 6-digit OTP code."""
    return "".join(random.choices(string.digits, k=settings.otp_length))
 
 
async def send_otp_sms(phone: str, code: str) -> bool:
    """
    Send OTP via Termii.
    Returns True if sent successfully, False otherwise.
    """
    message = (
        f"Your TrekkNG verification code is: {code}. "
        f"Valid for {settings.otp_expire_minutes} minutes. "
        f"Do not share this code with anyone."
    )
 
    # No API key — log to console (development mode)
    if not settings.termii_api_key:
        print(f"\n{'='*40}")
        print(f"📱 OTP for {phone}: {code}")
        print(f"{'='*40}\n")
        return True
 
    payload = {
        "to": phone,
        "from": settings.termii_sender_id,
        "sms": message,
        "type": "plain",
        "channel": "generic",
        "api_key": settings.termii_api_key,
    }
 
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{settings.termii_base_url}/api/sms/send",
                json=payload,
            )
            data = response.json()
 
            # Termii returns message_id on success
            if response.status_code == 200 and data.get("message_id"):
                return True
 
            print(f"Termii error: {data}")
            return False
 
    except Exception as e:
        print(f"SMS send failed: {e}")
        return False
 