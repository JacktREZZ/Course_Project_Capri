from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_llm
from app.schemas.report import (
    OutlineRequest,
    ProofreadRequest,
    ReportResponse,
    SummarizeRequest,
)
from app.services import prompts
from app.services.llm.base import ChatTurn, LLMError, LLMProvider

router = APIRouter(prefix="/api/reports", tags=["reports"])


async def _run(llm: LLMProvider, system: str, user_text: str) -> ReportResponse:
    try:
        result = await llm.generate([ChatTurn("user", user_text)], system_instruction=system)
    except LLMError as exc:
        raise HTTPException(502, f"LLM error: {exc}") from exc
    return ReportResponse(result=result)


@router.post("/outline", response_model=ReportResponse)
async def outline(body: OutlineRequest, llm: LLMProvider = Depends(get_llm)):
    system = prompts.OUTLINE_SYSTEM.format(report_type=body.report_type)
    return await _run(llm, system, body.topic)


@router.post("/proofread", response_model=ReportResponse)
async def proofread(body: ProofreadRequest, llm: LLMProvider = Depends(get_llm)):
    return await _run(llm, prompts.PROOFREAD_SYSTEM.format(tone=body.tone), body.text)


@router.post("/summarize", response_model=ReportResponse)
async def summarize(body: SummarizeRequest, llm: LLMProvider = Depends(get_llm)):
    return await _run(llm, prompts.SUMMARIZE_SYSTEM, body.text)
