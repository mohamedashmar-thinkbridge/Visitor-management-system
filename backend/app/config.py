from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Core
    jwt_secret: str = "dev-only-insecure-secret"
    jwt_algorithm: str = "HS256"
    session_hours: int = 12
    environment: str = "development"
    cors_origins: list[str] = ["http://localhost:3000"]

    # Mongo
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "visitor_log"

    # Blob
    azure_storage_connection_string: str = ""
    azure_blob_container: str = "visitor-files"
    sas_ttl_minutes: int = 15

    # Email
    sendgrid_api_key: str = ""
    email_from: str = "noreply@example.com"
    email_from_name: str = "Visitor Desk"

    # Seed
    seed_admin_email: str = "admin@example.com"
    seed_admin_password: str = "ChangeMe123!"
    seed_admin_name: str = "Platform Admin"

    # Policy
    photo_retention_days: int = 90
    max_upload_mb: int = 10
    public_app_url: str = "http://localhost:3000"

    @property
    def is_prod(self) -> bool:
        return self.environment.lower() in ("production", "prod")

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
