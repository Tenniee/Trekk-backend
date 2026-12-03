from pydantic_settings import BaseSettings
from functools import lru_cache
 
 
class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:password@localhost:5432/trekkng"
    sync_database_url: str = "postgresql://postgres:password@localhost:5432/trekkng"
    secret_key: str = "dev-secret-key"
    environment: str = "development"
 
    # Google Maps
    google_maps_api_key: str = ""
 
    # Termii SMS
    termii_api_key: str = ""
    termii_sender_id: str = "N-Alert"
    termii_base_url: str = "https://v3.api.termii.com"
 
    # JWT
    jwt_secret: str = "trekkng_jwt_super_secret_change_in_prod"
    jwt_expire_minutes: int = 43200  # 30 days
 
    # Routing
    boarding_radius_m: int = 400
    walking_radius_m: int = 800
 
    # OTP
    otp_expire_minutes: int = 10
    otp_length: int = 6
 
    class Config:
        env_file = ".env"
 
 
@lru_cache
def get_settings() -> Settings:
    return Settings()
 
