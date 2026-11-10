from pydantic_settings import BaseSettings, SettingsConfigDict


class BotSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    discord_token: str
    discord_guild_id: int
    discord_officer_role_ids: str = ""  # comma-separated
    discord_raider_category: str = "Feedbacks"
    database_url: str
    # Public web URL, shared with web/config.py: the vault reminder links to its /vault/ page.
    base_url: str = "http://localhost:5010"

    bnet_client_id: str
    bnet_client_secret: str
    bnet_region: str = "eu"

    discord_apply_channel_id: int | None = None
    # Fallback channel for BoE notifications when the looting raider has no personal Feedbacks
    # channel (e.g. an officer whose character was never set up with one): see bot/cogs/boes.py.
    discord_boe_fallback_channel_id: int | None = None
    # User DM'd nightly with any sold BoEs still owing a player payout or guild bank deposit: see
    # bot/cogs/boes.py's outstanding_loop.
    discord_boe_outstanding_reminder_user_id: int | None = None

    warcraftlogs_client_id: str
    warcraftlogs_client_secret: str
    warcraftlogs_guild_id: int
    wcl_ingestion_enabled: bool = True

    # Groq API key (free tier) for /summary's channel catch-up. Empty disables the command.
    groq_api_key: str = ""

    def officer_role_id_set(self) -> set[int]:
        return {
            int(r.strip())
            for r in self.discord_officer_role_ids.split(",")
            if r.strip()
        }


settings = BotSettings()
