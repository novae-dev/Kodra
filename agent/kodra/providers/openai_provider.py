from typing import Any, Dict, Optional
import httpx
from kodra.models.plan import ExecutionPlan, PlanStep
from kodra.providers.base import BaseLLMProvider
from kodra.providers.parser import PLAN_SYSTEM_PROMPT, parse_plan_json, render_project_context
from kodra.providers.http import post_with_retry


class OpenAIProvider(BaseLLMProvider):
    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gpt-5.4",
        base_url: str = "https://api.openai.com/v1",
        extra_headers: Optional[Dict[str, str]] = None,
        name: str = "openai",
        key_name: str = "OPENAI_API_KEY",
    ):
        self.api_key = api_key or ""
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.extra_headers = extra_headers or {}
        self._name = name
        self.key_name = key_name

    @property
    def name(self) -> str:
        return self._name

    def _call_api(self, messages: list) -> str:
        if not self.api_key:
            raise ValueError(f"{self.name} API key is missing. Set {self.key_name} or configure Kodra settings.")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        headers.update(self.extra_headers)
        payload = {
            "model": self.model,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }

        with httpx.Client(timeout=60.0) as client:
            resp = post_with_retry(client, f"{self.base_url}/chat/completions", self.name, headers=headers, json=payload, on_retry=getattr(self, "on_retry", None))
            data = resp.json()
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise RuntimeError(f"{self.name} returned no usable message content") from exc
            if not isinstance(content, str):
                raise RuntimeError(f"{self.name} returned non-text message content")
            return content

    def generate_plan(self, task: str, context: Dict[str, Any]) -> ExecutionPlan:
        ctx_prompt = render_project_context(context)
        messages = [
            {"role": "system", "content": PLAN_SYSTEM_PROMPT},
            {"role": "user", "content": f"Task: {task}\nContext:\n{ctx_prompt}"},
        ]
        content = self._call_api(messages)
        return parse_plan_json(content, task)

    def analyze_failure(
        self,
        task: str,
        step: PlanStep,
        error_output: str,
        context: Dict[str, Any],
    ) -> ExecutionPlan:
        messages = [
            {"role": "system", "content": PLAN_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"A step failed in the task '{task}'.\n"
                    f"Failed Step: {step.model_dump_json()}\nError Output:\n{error_output}\n"
                    f"Current project context:\n{render_project_context(context)}\n"
                    f"Generate a repair ExecutionPlan containing only the steps to fix and retry."
                ),
            },
        ]
        content = self._call_api(messages)
        plan = parse_plan_json(content, f"Repair: {task}")
        plan.metadata["is_repair"] = True
        return plan

    def chat(self, message: str, context: Dict[str, Any]) -> str:
        messages = [
            {
                "role": "system",
                "content": "You are Kodra, an autonomous AI software engineering pair programmer.",
            },
            {"role": "user", "content": f"Context: {render_project_context(context)}\nUser: {message}"},
        ]
        return self._call_api(messages)
