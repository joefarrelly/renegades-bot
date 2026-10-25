from pydantic_settings import BaseSettings, SettingsConfigDict


class WebSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    secret_key: str
    base_url: str = "http://localhost:8000"
    google_client_id: str
    google_client_secret: str
    super_admin_email: str
    # Comma-separated: non-super-admin officers who can also use /quiz/ (see
    # web/deps.py:can_access_quiz).
    quiz_admin_emails: str = ""
    bnet_client_id: str
    bnet_client_secret: str
    bnet_region: str = "eu"
    wowaudit_api_key: str
    droptimizer_automation_enabled: bool = True
    qe_automation_enabled: bool = True

    discord_token: str
    discord_guild_id: int
    discord_officer_role_ids: str = ""  # comma-separated
    discord_raider_category: str = "Feedbacks"

    def quiz_admin_email_set(self) -> set[str]:
        return {
            e.strip().lower() for e in self.quiz_admin_emails.split(",") if e.strip()
        }

    def officer_role_id_set(self) -> set[int]:
        return {
            int(r.strip())
            for r in self.discord_officer_role_ids.split(",")
            if r.strip()
        }


settings = WebSettings()
