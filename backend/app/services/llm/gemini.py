from google import genai
from google.genai import types

from app.services.llm.base import ChatTurn, LLMError, LLMProvider


class GeminiProvider(LLMProvider):
    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        self._client = genai.Client(api_key=api_key)
        self._model = model

    @staticmethod
    def _to_contents(turns: list[ChatTurn]) -> list[types.Content]:
        return [
            types.Content(
                role="model" if t.role == "assistant" else "user",
                parts=[types.Part(text=t.content)],
            )
            for t in turns
        ]

    async def generate(self, turns, system_instruction=None, tools=None) -> str:
        try:
            resp = await self._client.aio.models.generate_content(
                model=self._model,
                contents=self._to_contents(turns),
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.7,
                    # Python callables are executed automatically and their results fed back.
                    tools=tools or None,
                ),
            )
        except Exception as exc:  # SDK raises various error types
            raise LLMError(str(exc)) from exc
        if not resp.text:
            raise LLMError("The model returned an empty response")
        return resp.text
