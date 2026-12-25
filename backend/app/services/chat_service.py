from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Conversation, Message
from app.services.chat_tools import build_tools
from app.services.internship_service import describe_times
from app.services.llm.base import ChatTurn, LLMProvider
from app.services.notifier import Notifier
from app.services.prompts import CHAT_SYSTEM
from app.services.reminder_service import now_local
from app.services.weather_service import OpenMeteoClient


def get_or_create_conversation(
    db: Session, conversation_id: int | None, first_message: str
) -> Conversation | None:
    if conversation_id is None:
        convo = Conversation(title=first_message[:60])
        db.add(convo)
        db.flush()
        return convo
    return db.get(Conversation, conversation_id)


def recent_turns(db: Session, conversation_id: int) -> list[ChatTurn]:
    limit = get_settings().max_history_messages
    rows = db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.id.desc())
        .limit(limit)
    ).all()
    return [ChatTurn(role=m.role, content=m.content) for m in reversed(rows)]  # type: ignore[arg-type]


async def reply_to(
    db: Session,
    llm: LLMProvider,
    convo: Conversation,
    user_message: str,
    weather: OpenMeteoClient | None = None,
    notifier: Notifier | None = None,
) -> str:
    now = now_local()
    system = CHAT_SYSTEM.format(
        now=now.strftime("%Y-%m-%dT%H:%M:%S"),
        weekday=now.strftime("%A"),
        timezone=get_settings().app_timezone,
        check_times=describe_times(get_settings().check_times),
    )
    turns = recent_turns(db, convo.id) + [ChatTurn("user", user_message)]
    reply = await llm.generate(turns, system_instruction=system, tools=build_tools(db, weather, llm, notifier))
    # Tool calls only flushed. Commit task changes and messages together, after the LLM
    # succeeded; if it failed, the route rolls everything back (no half-applied turns).
    db.add_all(
        [
            Message(conversation_id=convo.id, role="user", content=user_message),
            Message(conversation_id=convo.id, role="assistant", content=reply),
        ]
    )
    db.commit()
    return reply
