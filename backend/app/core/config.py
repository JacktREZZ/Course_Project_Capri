import re
from datetime import time
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def parse_check_times(value: str) -> list[time]:
    """'08:00, 20:00' -> [08:00, 20:00] (sorted, no duplicates). Raises ValueError if malformed."""
    try:
        times = sorted({time.fromisoformat(part.strip()) for part in value.split(",") if part.strip()})
    except ValueError:
        raise ValueError(f"expected times like '08:00,20:00', got {value!r}") from None
    if not times:
        raise ValueError("at least one check time is required, e.g. '08:00,20:00'")
    return times


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Capri"
    database_url: str = "sqlite:///./app.db"
    gemini_api_key: str = ""
    # Model names get retired; keep this configurable instead of hard-coding it.
    gemini_model: str = "gemini-3.5-flash-lite"
    max_history_messages: int = 20
    # Task due times are stored as local wall-clock time in this zone.
    app_timezone: str = "UTC"
    cors_origins: list[str] = ["http://localhost:5173"]

    # Reminders
    enable_scheduler: bool = True  # background loops: reminders, internship checks, weather
    scheduler_interval_seconds: int = 30
    day_of_reminder_hour: int = 8  # "day of the event" reminder fires at this local hour

    # Internship watcher
    internship_check_times: str = "08:00,20:00"  # local times of day every search runs
    internship_poll_seconds: int = 60  # how often the loop looks for searches that are due
    internship_retry_minutes: int = 15  # retry delay when every source failed
    jooble_api_key: str = ""  # free key from https://<jooble_site>/api/about
    jooble_site: str = "jooble.org"  # one site per country: jooble.org = USA, tr.jooble.org = Turkey

    # Morning weather report (Open-Meteo: free, no API key)
    weather_enabled: bool = True
    weather_city: str = "Istanbul"
    weather_latitude: float | None = None  # set both to skip the city lookup
    weather_longitude: float | None = None
    weather_report_hour: int = 8
    weather_report_minute: int = 0
    weather_catchup_hours: int = 3  # PC started late? still send until this long after the hour
    weather_retry_minutes: int = 10  # after a failed attempt (no internet, Telegram down)
    weather_language: str = "English"  # language of the generated message

    # Every notification (reminders, internship alerts, weather) goes through Telegram.
    telegram_bot_token: str = ""  # from @BotFather
    telegram_chat_id: str = ""  # your chat id (see README)

    @field_validator("internship_check_times")
    @classmethod
    def _check_times_are_valid(cls, value: str) -> str:
        parse_check_times(value)
        return value

    @field_validator("jooble_site")
    @classmethod
    def _jooble_site_is_valid(cls, value: str) -> str:
        value = value.strip().lower()
        if not re.fullmatch(r"([a-z]{2}\.)?jooble\.org", value):  # the API key is sent to this host
            raise ValueError(f"expected a Jooble site like 'tr.jooble.org', got {value!r}")
        return value

    @property
    def check_times(self) -> list[time]:
        return parse_check_times(self.internship_check_times)


@lru_cache
def get_settings() -> Settings:
    return Settings()
