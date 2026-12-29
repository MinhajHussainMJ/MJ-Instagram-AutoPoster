from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str | None = None
    data_dir: str = "./var"
    jwt_secret: str
    meta_app_id: str | None = None
    meta_app_secret: str | None = None
    meta_api_version: str = "v22.0"
    meta_redirect_uri: str | None = None
    token_encryption_key: str
    oauth_state_secret: str
    cron_secret: str
    public_api_url: str = "http://localhost:8000"
    frontend_origin: str = "http://localhost:3000"
    instagram_test_mode: bool = False
    signup_enabled: bool = True
    max_image_size_mb: int = 20
    resend_api_key: str | None = None
    resend_from_email: str | None = None
    notification_email: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()