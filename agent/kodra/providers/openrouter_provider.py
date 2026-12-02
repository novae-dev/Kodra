"""OpenRouter integration using its OpenAI-compatible chat completions API."""
from typing import Optional

from kodra.providers.openai_provider import OpenAIProvider


class OpenRouterProvider(OpenAIProvider):
    def __init__(self, api_key: Optional[str] = None, model: str = "openai/gpt-5.4"):
        super().__init__(
            api_key=api_key,
            model=model,
            base_url="https://openrouter.ai/api/v1",
            extra_headers={"X-Title": "Kodra"},
            name="openrouter",
            key_name="OPENROUTER_API_KEY",
        )
