from typing import Literal

from pydantic import BaseModel, Field


class OutlineRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=500)
    report_type: Literal["academic", "technical", "professional"] = "academic"


class ProofreadRequest(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    tone: Literal["formal", "professional", "friendly"] = "professional"


class SummarizeRequest(BaseModel):
    text: str = Field(min_length=1, max_length=50000)


class ReportResponse(BaseModel):
    result: str  # Markdown
