from pathlib import Path
from functools import lru_cache
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# .env sits in the backend folder, next to the "app" folder, no matter where you start uvicorn from
BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        extra="ignore",          # extra lines in .env won't crash the app
    )

    database_url: str = "postgresql+asyncpg://postgres:password@localhost:5432/trekkng"
    sync_database_url: str = "postgresql://postgres:password@localhost:5432/trekkng"
    secret_key: str = "dev-secret-key"
    environment: str = "development"

    # Admin editing (temporary shared key)
    admin_api_key: str = ""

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

    @model_validator(mode="after")
    def _require_secrets_outside_dev(self):
        if self.environment != "development":
            missing = [n for n in ("database_url", "secret_key", "jwt_secret") if not getattr(self, n)]
            if missing:
                raise ValueError(f"Missing required settings: {', '.join(missing)}")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()