from typing import Optional
from kodra.config import settings
from kodra.providers.base import BaseLLMProvider
from kodra.providers.mock_provider import MockProvider
from kodra.providers.openai_provider import OpenAIProvider
from kodra.providers.anthropic_provider import AnthropicProvider
from kodra.providers.gemini_provider import GeminiProvider
from kodra.providers.ollama_provider import OllamaProvider
from kodra.providers.openrouter_provider import OpenRouterProvider
from kodra.credentials import get_credential
import os


def _api_key(provider: str, env_name: str, configured: Optional[str], override: Optional[str]) -> Optional[str]:
    key = override or os.environ.get(env_name) or configured
    if key:
        return key
    try:
        return get_credential(provider)
    except OSError:
        return None


class ProviderFactory:
    @staticmethod
    def get_provider(
        provider_name: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
    ) -> BaseLLMProvider:
        name = (provider_name or settings.provider or "gemini").lower().strip()

        if name == "mock":
            return MockProvider()

        if name == "openai":
            key = _api_key(name, "OPENAI_API_KEY", settings.openai_api_key, api_key)
            m = model or settings.model or "gpt-5.4"
            return OpenAIProvider(api_key=key, model=m)

        if name == "anthropic":
            key = _api_key(name, "ANTHROPIC_API_KEY", settings.anthropic_api_key, api_key)
            m = model or settings.model or "claude-sonnet-5"
            return AnthropicProvider(api_key=key, model=m)

        if name == "gemini":
            key = _api_key(name, "GEMINI_API_KEY", settings.gemini_api_key, api_key)
            m = model or settings.model or "gemini-3.8-flash"
            return GeminiProvider(api_key=key, model=m)

        if name == "ollama":
            m = model or settings.model or "qwen3.5:4b"
            return OllamaProvider(host=settings.ollama_host, model=m)

        if name == "groq":
            key = _api_key(name, "GROQ_API_KEY", settings.groq_api_key, api_key)
            m = model or settings.model or "llama-3.3-70b-versatile"
            return OpenAIProvider(
                api_key=key,
                model=m,
                base_url="https://api.groq.com/openai/v1",
                name="groq",
                key_name="GROQ_API_KEY",
            )

        if name == "openrouter":
            key = _api_key(name, "OPENROUTER_API_KEY", settings.openrouter_api_key, api_key)
            m = model or settings.model or "openai/gpt-5.4"
            return OpenRouterProvider(api_key=key, model=m)

        if name in ("opencode", "opencode-zen", "zen"):
            key = _api_key("opencode", "OPENCODE_API_KEY", settings.opencode_api_key, api_key)
            m = model or settings.model or "kimi-k2.5"
            return OpenAIProvider(api_key=key, model=m, base_url="https://opencode.ai/zen/v1", name="opencode", key_name="OPENCODE_API_KEY")

        raise ValueError(f"Unknown provider '{name}'. Choose mock, gemini, openai, anthropic, openrouter, groq, or ollama.")

    @staticmethod
    def diagnostics() -> list[dict[str, str | bool]]:
        """Return safe provider status without exposing key values."""
        providers = [
            ("mock", None, "mock", "test-only"),
            ("gemini", "gemini_api_key", "gemini-3.8-flash", "remote"),
            ("openai", "openai_api_key", "gpt-5.4", "remote"),
            ("anthropic", "anthropic_api_key", "claude-sonnet-5", "remote"),
            ("openrouter", "openrouter_api_key", "openai/gpt-5.4", "remote"),
            ("opencode", "opencode_api_key", "kimi-k2.5", "remote"),
            ("groq", "groq_api_key", "llama-3.3-70b-versatile", "remote"),
            ("ollama", None, "qwen3.5:4b", "local"),
        ]
        result = []
        for name, key_attr, default_model, mode in providers:
            configured = bool(getattr(settings, key_attr)) if key_attr else True
            if key_attr and not configured:
                try:
                    configured = bool(get_credential(name))
                except OSError:
                    configured = False
            if name == "ollama":
                configured = True
            selected_model = settings.model if settings.provider == name else None
            result.append({"name": name, "configured": configured, "model": selected_model or default_model, "mode": mode})
        return result
