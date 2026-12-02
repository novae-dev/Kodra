import json
from typing import Any, Dict, Optional
import httpx
from kodra.models.plan import ExecutionPlan, PlanStep
from kodra.providers.base import BaseLLMProvider
from kodra.providers.parser import PLAN_SYSTEM_PROMPT, parse_plan_json, render_project_context
from kodra.providers.http import post_with_retry


class AnthropicProvider(BaseLLMProvider):
    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "claude-sonnet-5",
    ):
        self.api_key = api_key or ""
        self.model = model
        self.base_url = "https://api.anthropic.com/v1"

    @property
    def name(self) -> str:
        return "anthropic"

    def _call_api(self, prompt: str, system_prompt: str = PLAN_SYSTEM_PROMPT) -> str:
        if not self.api_key:
            raise ValueError("Anthropic API key is missing. Set ANTHROPIC_API_KEY or configure in Kodra settings.")

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "max_tokens": 4096,
            "system": system_prompt,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }

        with httpx.Client(timeout=60.0) as client:
            resp = post_with_retry(client, f"{self.base_url}/messages", "Anthropic", headers=headers, json=payload, on_retry=getattr(self, "on_retry", None))
            data = resp.json()
            try:
                return data["content"][0]["text"]
            except (KeyError, IndexError, TypeError) as exc:
                raise RuntimeError("Anthropic returned no usable message content") from exc

    def generate_plan(self, task: str, context: Dict[str, Any]) -> ExecutionPlan:
        ctx_prompt = render_project_context(context)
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
            f"Current project context:\n{render_project_context(context)}\n"
            f"Generate a repair ExecutionPlan containing only the steps to fix and retry."
        )
        content = self._call_api(prompt)
        plan = parse_plan_json(content, f"Repair: {task}")
        plan.metadata["is_repair"] = True
        return plan

    def chat(self, message: str, context: Dict[str, Any]) -> str:
        return self._call_api(
            f"Context: {render_project_context(context)}\nUser: {message}",
            system_prompt="You are Kodra, an autonomous AI software engineering pair programmer.",
        )
