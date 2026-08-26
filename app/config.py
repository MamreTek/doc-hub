from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://dochub:change-me@localhost:5432/dochub"
    session_secret: str = "development-only-secret-change-me"
    storage_root: Path = Path("data/files")
    bootstrap_email: str = "admin@example.com"
    bootstrap_password: str = "change-me-now"
    bootstrap_tenant: str = "Demo Company"
    download_token_ttl_seconds: int = 300
    extraction_provider: str = "fake"
    ocr_language: str = "en"
    ocr_min_native_text_chars: int = 40
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
