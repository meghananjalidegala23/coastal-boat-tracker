"""Application configuration loaded securely from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """Runtime settings for Coastal Boat Tracker."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE) if ENV_FILE.exists() else ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Real-time AISstream credentials (never exposed to frontend)
    aisstream_api_key: str = ""
    aisstream_subscription_mode: Literal["dynamic", "global"] = "dynamic"
    aisstream_ws_url: str = "wss://stream.aisstream.io/v0/stream"

    # Public browser key for Google Maps JS API (restrict by HTTP referrer in GCP)
    google_maps_browser_key: str = ""

    # PostgreSQL DSN in production; SQLite file path used as fallback
    database_url: str = ""
    sqlite_path: str = str(PROJECT_ROOT / "coastal_boats.db")

    # Vessel position freshness window in seconds (default: 15 minutes)
    vessel_ttl_seconds: int = 900

    # CORS origins (comma-separated)
    cors_origins: str = "*"

    # Server configuration
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"

    def cors_origin_list(self) -> list[str]:
        """Parse comma-separated CORS origins."""
        raw = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        return raw or ["*"]


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
