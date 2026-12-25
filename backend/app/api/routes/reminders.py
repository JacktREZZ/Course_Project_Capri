from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_notifier
from app.services.notifier import Notifier

router = APIRouter(prefix="/api/reminders", tags=["reminders"])


@router.post("/test")
async def test_notification(notifier: Notifier = Depends(get_notifier)):
    """Send a sample message to your Telegram chat to check that notifications work."""
    try:
        await notifier.send("Capri", "Notifications are working.")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Telegram delivery failed: {exc}") from exc
    return {"sent": True}
