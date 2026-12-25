from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_llm_or_none, get_notifier, get_weather_client
from app.core.config import get_settings
from app.core.database import get_db
from app.services.llm.base import LLMProvider
from app.services.notifier import Notifier
from app.services.reminder_service import now_local
from app.services.weather_service import (
    OpenMeteoClient,
    WeatherError,
    compose_message,
    facts_for,
    load_prefs,
)

router = APIRouter(prefix="/api/weather", tags=["weather"])


async def _compose(client: OpenMeteoClient, llm: LLMProvider | None, db: Session, morning: bool):
    cfg = get_settings()
    try:
        facts = await facts_for(client, cfg, now_local(), "today", load_prefs(db, cfg).city)
    except WeatherError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return facts, await compose_message(facts, llm, [], cfg.weather_language, morning=morning)


@router.get("/preview")
async def preview(
    client: OpenMeteoClient = Depends(get_weather_client),
    llm: LLMProvider | None = Depends(get_llm_or_none),
    db: Session = Depends(get_db),
):
    """Fetch today's forecast and write the morning message, without sending anything.
    Call it repeatedly to see that the wording changes."""
    facts, message = await _compose(client, llm, db, morning=True)
    return {"facts": facts.for_prompt(), "message": message}


@router.post("/send-now")
async def send_now(
    client: OpenMeteoClient = Depends(get_weather_client),
    llm: LLMProvider | None = Depends(get_llm_or_none),
    notifier: Notifier = Depends(get_notifier),
    db: Session = Depends(get_db),
):
    """Send a weather message to Telegram right now (doesn't count as the daily report)."""
    _, message = await _compose(client, llm, db, morning=False)
    try:
        await notifier.send("", message)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Telegram delivery failed: {exc}") from exc
    return {"sent": True, "message": message}
