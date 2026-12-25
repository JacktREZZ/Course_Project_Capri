from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_llm, get_notifier_or_none, get_weather_client
from app.core.database import get_db
from app.models import Conversation
from app.schemas.chat import ChatRequest, ChatResponse, ConversationOut, MessageOut
from app.services import chat_service
from app.services.llm.base import LLMError, LLMProvider
from app.services.notifier import Notifier
from app.services.weather_service import OpenMeteoClient

router = APIRouter(prefix="/api/chat", tags=["chat"])


@router.post("", response_model=ChatResponse)
async def chat(
    body: ChatRequest,
    db: Session = Depends(get_db),
    llm: LLMProvider = Depends(get_llm),
    weather: OpenMeteoClient = Depends(get_weather_client),
    notifier: Notifier | None = Depends(get_notifier_or_none),
):
    convo = chat_service.get_or_create_conversation(db, body.conversation_id, body.message)
    if convo is None:
        raise HTTPException(404, "Conversation not found")
    try:
        reply = await chat_service.reply_to(db, llm, convo, body.message, weather, notifier)
    except LLMError as exc:
        db.rollback()
        raise HTTPException(502, f"LLM error: {exc}") from exc
    return ChatResponse(conversation_id=convo.id, reply=reply)


@router.get("", response_model=list[ConversationOut])
def list_conversations(db: Session = Depends(get_db)):
    return db.scalars(select(Conversation).order_by(Conversation.id.desc())).all()


@router.get("/{conversation_id}/messages", response_model=list[MessageOut])
def get_messages(conversation_id: int, db: Session = Depends(get_db)):
    convo = db.get(Conversation, conversation_id)
    if convo is None:
        raise HTTPException(404, "Conversation not found")
    return convo.messages


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: int, db: Session = Depends(get_db)):
    convo = db.get(Conversation, conversation_id)
    if convo is None:
        raise HTTPException(404, "Conversation not found")
    db.delete(convo)
    db.commit()
