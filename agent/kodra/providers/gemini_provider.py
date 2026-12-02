from typing import Any, Dict, Optional
import httpx
from kodra.models.plan import ExecutionPlan, PlanStep
from kodra.providers.base import BaseLLMProvider
from kodra.providers.parser import PLAN_SYSTEM_PROMPT, parse_plan_json, render_project_context
from kodra.providers.http import post_with_retry


class GeminiProvider(BaseLLMProvider):
    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gemini-3.8-flash",
    ):
        self.api_key = api_key or ""
        self.model = model
        self.base_url = "https://generativelanguage.googleapis.com/v1beta/models"

    @property
    def name(self) -> str:
        return "gemini"

    def _call_api(self, prompt: str, system_prompt: str = PLAN_SYSTEM_PROMPT) -> str:
        if not self.api_key:
            raise ValueError("Gemini API key is missing. Set GEMINI_API_KEY or configure in Kodra settings.")

        url = f"{self.base_url}/{self.model}:generateContent"
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 8192},
        }

        with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
            resp = post_with_retry(client, url, "Gemini", headers=headers, json=payload, on_retry=getattr(self, "on_retry", None))
            data = resp.json()
            try:
                return data["candidates"][0]["content"]["parts"][0]["text"]
            except (KeyError, IndexError, TypeError) as exc:
                reason = data.get("promptFeedback", {}).get("blockReason") or data.get("error", {}).get("message")
                suffix = f": {reason}" if reason else ""
                raise RuntimeError(f"Gemini returned no usable content{suffix}") from exc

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
