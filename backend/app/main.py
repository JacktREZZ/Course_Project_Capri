import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

import app.models  # noqa: F401  (registers tables on Base.metadata)
from app.api.deps import get_job_sources, get_llm_or_none, get_notifier_or_none, get_weather_client
from app.api.routes import chat, internships, reminders, reports, tasks, weather
from app.core.config import get_settings
from app.core.database import Base, engine
from app.core.logging_setup import configure_logging
from app.services import health as loop_health
from app.services.scheduler import run_forever, run_internship_checks, run_weather_reports


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)  # swap for Alembic migrations later
    background: list[asyncio.Task] = []
    notifier = get_notifier_or_none()
    if settings.enable_scheduler:
        if notifier is None:
            # Starting the loops anyway would mark reminders as "sent" without delivering them.
            # Without them nothing is lost: everything due is delivered once Telegram works.
            logger.warning(
                "TELEGRAM IS NOT CONFIGURED: reminders, internship alerts and the weather report "
                "are OFF. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in backend/.env and restart."
            )
        else:
            # each loop must report in regularly: /health shows if one died or hung
            silence = max(120, 5 * settings.scheduler_interval_seconds)
            for name in ("reminders", "internships", "weather"):
                loop_health.register(name, silence)
            # 1) reminders for your task dates
            background.append(
                asyncio.create_task(run_forever(notifier, settings.scheduler_interval_seconds))
            )
            # 2) internship searches: new openings at the configured daily check times
            background.append(
                asyncio.create_task(
                    run_internship_checks(get_job_sources(), notifier, settings.internship_poll_seconds)
                )
            )
            # 3) the daily weather text (on/off, time and city can be changed in chat)
            background.append(
                asyncio.create_task(
                    run_weather_reports(
                        get_weather_client(), get_llm_or_none, notifier, settings.scheduler_interval_seconds
                    )
                )
            )
    try:
        yield
    finally:
        loop_health.reset()
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        if notifier is not None:
            await notifier.aclose()  # close Telegram's HTTP connection pool
        for source in get_job_sources():
            await source.aclose()
        await get_weather_client().aclose()


configure_logging()
logger = logging.getLogger("capri")
settings = get_settings()
app = FastAPI(title=settings.app_name, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat.router)
app.include_router(tasks.router)
app.include_router(reports.router)
app.include_router(reminders.router)
app.include_router(internships.router)
app.include_router(weather.router)


@app.get("/health", tags=["meta"])
def health():
    """Liveness plus what the control panel needs to show. ``telegram: false`` means no notification
    can be delivered until it is configured; ``loops`` is empty when the background loops are off."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        database = True
    except Exception:
        database = False
    return {
        "status": "ok" if database else "degraded",
        "database": database,
        "telegram": get_notifier_or_none() is not None,
        "gemini": bool(settings.gemini_api_key),
        **loop_health.snapshot(),
    }


# Serve the built React app (frontend/dist) at "/". Mounted last so /api/* and /health win.
# During development you can skip this and use the Vite dev server on :5173 instead.
_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")
