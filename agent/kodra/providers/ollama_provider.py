import json
import os
from typing import Any, Dict, Optional
import httpx
from kodra.models.plan import ExecutionPlan, PlanStep
from kodra.providers.base import BaseLLMProvider
from kodra.providers.parser import PLAN_SYSTEM_PROMPT, estimate_tokens, parse_plan_json, render_project_context
from kodra.providers.http import post_with_retry


class OllamaProvider(BaseLLMProvider):
    def __init__(
        self,
        host: str = "http://localhost:11434",
        model: str = "qwen3.5:4b",
        context_window: Optional[int] = None,
    ):
        self.host = host.rstrip("/")
        self.model = model
        self.context_window = context_window or int(os.environ.get("KODRA_CONTEXT_WINDOW", "8192"))
        self.timeout_sec = float(os.environ.get("KODRA_OLLAMA_TIMEOUT_SEC", "300"))
        self.max_output_tokens = int(os.environ.get("KODRA_OLLAMA_MAX_OUTPUT_TOKENS", str(min(2048, self.context_window // 4))))
        self.think = os.environ.get("KODRA_OLLAMA_THINK", "false").strip().lower() in {"1", "true", "yes"}

    @property
    def name(self) -> str:
        return "ollama"

    def check_connectivity(self, timeout: float = 2.0) -> tuple[bool, str]:
        """Check the local Ollama API and confirm the configured model is installed."""
        try:
            response = httpx.get(f"{self.host}/api/tags", timeout=timeout)
            response.raise_for_status()
            models = response.json().get("models", [])
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            return False, f"Ollama unavailable at {self.host}: {type(exc).__name__}: {exc}"
        names = {item.get("name", "") for item in models if isinstance(item, dict)}
        available = any(name == self.model or name.split(":", 1)[0] == self.model.split(":", 1)[0] for name in names)
        if not available:
            return False, f"Ollama is reachable at {self.host}, but model '{self.model}' is not installed. Available models: {', '.join(sorted(names)) or '(none)'}"
        return True, f"Ollama reachable; model '{self.model}' is installed."

    def _call_api(self, prompt: str, system_prompt: str = PLAN_SYSTEM_PROMPT) -> str:
        url = f"{self.host}/api/generate"
        payload = {
            "model": self.model,
            "prompt": prompt,
            "system": system_prompt,
            "stream": False,
            "format": "json",
            "think": self.think,
            "options": {
                "num_ctx": self.context_window,
                "num_predict": max(64, min(self.context_window // 2, self.max_output_tokens)),
            },
        }
        prompt_tokens = estimate_tokens(system_prompt + prompt)
        if prompt_tokens + payload["options"]["num_predict"] > self.context_window:
            raise ValueError(
                f"Ollama request needs about {prompt_tokens + payload['options']['num_predict']} tokens, "
                f"but {self.model} is configured for {self.context_window}. "
                "Reduce project context or increase KODRA_CONTEXT_WINDOW if the model and hardware allow it."
            )

        with httpx.Client(timeout=httpx.Timeout(self.timeout_sec, connect=10.0)) as client:
            resp = post_with_retry(client, url, "Ollama", json=payload, on_retry=getattr(self, "on_retry", None))
            data = resp.json()
            response = data.get("response", "")
            if not response:
                raise RuntimeError("Ollama returned an empty response; confirm the model is available locally")
            return response

    def generate_plan(self, task: str, context: Dict[str, Any]) -> ExecutionPlan:
        ctx_prompt = render_project_context(context, max_tokens=max(1000, self.context_window - 3000))
        content = self._call_api(f"Task: {task}\nContext:\n{ctx_prompt}")
        return parse_plan_json(content, task)

    def analyze_failure(
        self,
        task: str,
        step: PlanStep,
        error_output: str,
        context: Dict[str, Any],
    ) -> ExecutionPlan:
        prompt = (
            f"A step failed in the task '{task}'.\n"
            f"Failed Step: {step.model_dump_json()}\nError Output:\n{error_output}\n"
            f"Current project context:\n{render_project_context(context, max_tokens=max(1000, self.context_window - 3000))}\n"
            f"Generate a repair ExecutionPlan containing only the steps to fix and retry."
        )
        content = self._call_api(prompt)
        plan = parse_plan_json(content, f"Repair: {task}")
        plan.metadata["is_repair"] = True
        return plan

    def chat(self, message: str, context: Dict[str, Any]) -> str:
        return self._call_api(
            f"Context: {render_project_context(context, max_tokens=max(1000, self.context_window - 3000))}\nUser: {message}",
            system_prompt="You are Kodra, an autonomous AI software engineering pair programmer.",
        )
