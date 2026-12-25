from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal


class LLMError(Exception):
    """Any failure talking to the language model."""


@dataclass
class ChatTurn:
    role: Literal["user", "assistant"]
    content: str


class LLMProvider(ABC):
    """The only interface the rest of the app knows about.

    Swap Gemini for OpenAI/Claude/a fake by implementing this one method.
    """

    @abstractmethod
    async def generate(
        self,
        turns: list[ChatTurn],
        system_instruction: str | None = None,
        tools: list[Callable] | None = None,
    ) -> str:
        """Reply to the conversation. If `tools` are given, the model may call them
        (with automatic execution) before producing its final text."""
        ...
