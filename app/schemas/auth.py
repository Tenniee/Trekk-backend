from pydantic import BaseModel, field_validator
import re
 
 
def normalize_phone(phone: str) -> str:
    """
    Normalize Nigerian phone numbers to international format.
    Accepts: 08012345678, +2348012345678, 2348012345678
    Returns: +2348012345678
    """
    phone = phone.strip().replace(" ", "").replace("-", "")
 
    if phone.startswith("0"):
        phone = "+234" + phone[1:]
    elif phone.startswith("234") and not phone.startswith("+"):
        phone = "+" + phone
    elif not phone.startswith("+"):
        phone = "+234" + phone
 
    return phone
 
 
class RequestOTPSchema(BaseModel):
    phone: str
 
    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        normalized = normalize_phone(v)
        # Basic Nigerian number validation
        if not re.match(r"^\+234[789][01]\d{8}$", normalized):
            raise ValueError("Enter a valid Nigerian phone number e.g. 08012345678")
        return normalized
 
 
class VerifyOTPSchema(BaseModel):
    phone: str
    code: str
    display_name: str | None = None
 
    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        return normalize_phone(v)
 
    @field_validator("code")
    @classmethod
    def validate_code(cls, v: str) -> str:
        v = v.strip()
        if not v.isdigit() or len(v) != 6:
            raise ValueError("OTP must be 6 digits")
        return v
 
 
class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    phone: str
    display_name: str | None
    is_new_user: bool
