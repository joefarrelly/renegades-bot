from pydantic_settings import BaseSettings, SettingsConfigDict


class WebSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    secret_key: str
    base_url: str = "http://localhost:8000"
    google_client_id: str
    google_client_secret: str
    allowed_emails: str  # comma-separated
    bnet_client_id: str
    bnet_client_secret: str
    bnet_region: str = "eu"
    bnet_officer_max_rank: int = 2

    def allowed_email_set(self) -> set[str]:
        return {e.strip().lower() for e in self.allowed_emails.split(",")}


settings = WebSettings()
