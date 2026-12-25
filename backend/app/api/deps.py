from functools import lru_cache

from fastapi import HTTPException

from app.core.config import get_settings
from app.services.internship_sources import JobSource, build_sources
from app.services.llm.base import LLMError, LLMProvider
from app.services.llm.gemini import GeminiProvider
from app.services.notifier import Notifier, build_notifier
from app.services.weather_service import OpenMeteoClient

NOT_CONFIGURED = (
    "Telegram is not configured: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in backend/.env "
    "and restart the server"
)


@lru_cache
def _build_provider() -> LLMProvider:
    s = get_settings()
    return GeminiProvider(api_key=s.gemini_api_key, model=s.gemini_model)


def get_llm() -> LLMProvider:
    try:
        return _build_provider()
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def get_llm_or_none() -> LLMProvider | None:
    """For background jobs: no Gemini key/quota must not stop the job; it has a fallback."""
    try:
        return _build_provider()
    except LLMError:
        return None


@lru_cache
def get_notifier_or_none() -> Notifier | None:
    return build_notifier(get_settings())


def get_notifier() -> Notifier:
    notifier = get_notifier_or_none()
    if notifier is None:
        raise HTTPException(status_code=503, detail=NOT_CONFIGURED)
    return notifier


@lru_cache
def get_job_sources() -> list[JobSource]:
    return build_sources(get_settings())


@lru_cache
def get_weather_client() -> OpenMeteoClient:
    return OpenMeteoClient()
