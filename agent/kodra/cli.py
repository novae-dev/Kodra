"""Interactive terminal interface for the Kodra coding agent."""
import argparse
import difflib
import getpass
import hashlib
import json
import os
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from kodra.config import settings
from kodra.engine.executor import CommandExecutor
from kodra.engine.filesystem import FileSystemEngine
from kodra.engine.runner import PlanRunner
from kodra.engine.project import ProjectInspector
from kodra.models.plan import ExecutionPlan, OperationType, PlanStep, RiskLevel, StepStatus
from kodra.providers.factory import ProviderFactory
from kodra.security.policy import SecurityPolicy


class TaskPlanningError(RuntimeError):
    """A provider failed before Kodra received a valid plan."""


def _quote_argument(argument: str) -> str:
    return subprocess.list2cmdline([argument]) if os.name == "nt" else shlex.quote(argument)


def inspect_project(root: Path, fs: FileSystemEngine) -> Dict[str, Any]:
    """Backward-compatible project inspection entry point."""
    return ProjectInspector(root, fs).inspect("")


def _step_description(step) -> str:
    detail = f"{step.operation}: {step.path or step.command or ''}"
    return f"{step.title} — {detail}" if step.title else detail


def approve_plan(plan: ExecutionPlan, fs: FileSystemEngine, policy: SecurityPolicy,
                 assume_yes: bool = False) -> set[str]:
    approved = set()
    print(f"\nPlan: {plan.summary}")
    for index, step in enumerate(plan.steps, 1):
        violations = policy.validate_step(step)
        print(f"  {index}. {_step_description(step)} [{step.risk_level}]")
        if violations:
            print("     BLOCKED: " + "; ".join(violations))
            continue
        if step.operation in (OperationType.CREATE_FILE, OperationType.MODIFY_FILE, OperationType.REPLACE_TEXT):
            try:
                destination = policy.sanitize_path(step.path or "")
                if destination.exists() and step.operation == OperationType.CREATE_FILE:
                    print("     BLOCKED: file already exists; refusing to overwrite. Ask the model to modify it explicitly.")
                    continue
                if step.operation == OperationType.MODIFY_FILE and destination.exists():
                    old = fs.read_file(step.path or "")
                    if old == (step.content or ""):
                        print("     No changes; skipping.")
                        continue
                    print(f"     Existing file: {len(old)} chars → {len(step.content or '')} chars")
                    diff = fs.get_diff(step.path or "", step.content or "")
                    print("     Proposed diff:")
                    print("\n".join(diff.splitlines()[:80]))
                if step.operation == OperationType.REPLACE_TEXT and destination.exists():
                    old = fs.read_file(step.path or "")
                    if old.count(step.search_text or "") != 1:
                        print("     BLOCKED: exact source fragment no longer matches exactly once.")
                        continue
                    new = old.replace(step.search_text or "", step.replacement_text or "", 1)
                    diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), fromfile=f"a/{step.path}", tofile=f"b/{step.path}"))
                    print("     Proposed diff:")
                    print("\n".join(diff.splitlines()[:80]))
            except (OSError, UnicodeError) as exc:
                print(f"     Cannot inspect target: {exc}")
                continue
        if assume_yes and step.risk_level == "low" and step.operation in (OperationType.CREATE_DIR, OperationType.CREATE_FILE):
            approved.add(step.id)
            print("     Approved (low risk).")
        elif not step.requires_approval:
            approved.add(step.id)
            print("     Approved (no approval required).")
        else:
            answer = input("     Approve this step? [y/N] ").strip().lower()
            if answer in ("y", "yes"):
                approved.add(step.id)
    return approved


def add_verification_step(plan: ExecutionPlan, context: Dict[str, Any]) -> bool:
    edits = [step for step in plan.steps if step.operation in (
        OperationType.CREATE_FILE, OperationType.MODIFY_FILE, OperationType.REPLACE_TEXT
    )]
    verification_pattern = ("pytest", "unittest", "go test", "npm test", " test", "--test", "lint", "typecheck", "compile", "check", "build")
    already_verifies = any(
        step.operation == OperationType.RUN_COMMAND
        and any(marker in (step.command or "").lower() for marker in verification_pattern)
        for step in plan.steps
    )
    if not edits or already_verifies:
        return True
    discovered = context.get("verification_commands", [])
    if discovered:
        for check in discovered[:3]:
            plan.steps.append(PlanStep(
                title=check["title"],
                description="Run a verification command discovered from the existing project tooling.",
                operation=OperationType.RUN_COMMAND,
                command=check["command"],
                risk_level=RiskLevel.LOW,
                requires_approval=True,
            ))
        return True
    tests = context.get("test_files", [])
    if "Python" in context.get("tech_stack", []) and tests:
        plan.steps.append(PlanStep(
            title="Run project test suite",
            description="Run project tests found during inspection.",
            operation=OperationType.RUN_COMMAND,
            command="python -m pytest -q",
            risk_level=RiskLevel.LOW,
            requires_approval=True,
        ))
        return True
    else:
        changed_python = [step.path for step in edits if step.path and step.path.endswith(".py")]
        if not changed_python:
            code_suffixes = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".dart", ".go", ".rs", ".java", ".rb", ".php")
            return not any(step.path and step.path.lower().endswith(code_suffixes) for step in edits)
        command, title = "python -m compileall -q " + " ".join(_quote_argument(path) for path in changed_python), "Compile modified Python files"
    plan.steps.append(PlanStep(
        title=title,
        description="Verify code changes using detected project tests or the language compiler.",
        operation=OperationType.RUN_COMMAND,
        command=command,
        risk_level=RiskLevel.LOW,
        requires_approval=True,
    ))
    return True


def run_task(task: str, root: Path, provider, conversation: list[str], max_repairs: int = 2,
             assume_yes: bool = False) -> bool:
    policy = SecurityPolicy(root)
    fs = FileSystemEngine(root, policy)
    runner = PlanRunner(root, fs, CommandExecutor(root, settings.command_timeout_sec), policy)
    context = ProjectInspector(root, fs).inspect(task, conversation)
    print(f"Project: {context['project_name']} | Stack: {', '.join(context['tech_stack']) or 'not detected'}")
    files = len(context["project_files"])
    tests = len(context["test_files"])
    entries = len(context["entry_points"])
    print(f"Found {files} files, {tests} test file{'s' if tests != 1 else ''}, and {entries} likely entr{'y' if entries == 1 else 'ies'}.")
    print("Preparing relevant context...")
    print(f"Sending request to {provider.name}...")
    print("Waiting for model response...")
    try:
        plan = provider.generate_plan(task, context)
    except Exception as exc:
        raise TaskPlanningError(str(exc)) from exc
    print("Plan generated.")
    seen_plans = set()
    for attempt in range(max_repairs + 1):
        verification_available = add_verification_step(plan, context)
        valid, violations = policy.validate_plan(plan)
        if not valid:
            print("Plan rejected by validation:")
            for violation in violations:
                print(f"  - {violation}")
            return False
        fingerprint_data = [
            (step.operation, step.path, step.command, step.content, step.search_text, step.replacement_text)
            for step in plan.steps
        ]
        fingerprint = hashlib.sha256(json.dumps(fingerprint_data, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
        if fingerprint in seen_plans:
            print("Repair stopped because the provider repeated a plan that already failed.")
            return False
        seen_plans.add(fingerprint)
        approved = approve_plan(plan, fs, policy, assume_yes)
        if not approved:
            print("No steps approved; nothing executed.")
            return False
        print("Executing approved steps…")
        result = runner.execute_plan(plan, approved_step_ids=approved)
        for item in result.step_results:
            print(f"  {item.status}: {item.output or item.error or ''}")
            if item.error:
                print(f"    Error: {item.error}")
        if result.success and any(item.status == StepStatus.SKIPPED for item in result.step_results):
            print("Task is incomplete because one or more steps were not approved.")
            return False
        if any(item.interrupted for item in result.step_results):
            print("Task interrupted; no repair will be attempted.")
            return False
        if result.success:
            for step in plan.steps:
                if step.id not in approved or step.operation not in (OperationType.CREATE_FILE, OperationType.MODIFY_FILE, OperationType.REPLACE_TEXT):
                    continue
                try:
                    final_content = fs.read_file(step.path or "")
                    if step.operation in (OperationType.CREATE_FILE, OperationType.MODIFY_FILE) and final_content != (step.content or ""):
                        raise ValueError("file contents differ from the approved plan")
                    if step.operation == OperationType.REPLACE_TEXT and step.replacement_text not in final_content:
                        raise ValueError("replacement text was not found in the saved file")
                    print(f"  Verified file contents: {step.path}")
                except (OSError, UnicodeError, ValueError) as exc:
                    print(f"  Verification failed for {step.path}: {exc}")
                    return False
            if not verification_available:
                print("Code changes were saved, but no compatible project verifier is available; task is incomplete.")
                return False
            print("Task completed.")
            return True
        if attempt >= max_repairs:
            print(f"Task stopped after {attempt} repair attempt(s): {result.error or result.summary}")
            return False
        failed = next((s for s in plan.steps if s.status == StepStatus.FAILED), None)
        if failed is None:
            print("Some steps were declined; no repair attempted.")
            return False
        error = next((r.error for r in result.step_results if r.status == StepStatus.FAILED), result.error or "Unknown failure")
        print(f"Attempting repair {attempt + 1}/{max_repairs}…")
        context = ProjectInspector(root, fs).inspect(task, conversation)
        try:
            plan = provider.analyze_failure(task, failed, error, context)
        except Exception as exc:
            print(f"Could not generate repair plan: {exc}")
            return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kodra", description="Kodra — AI coding agent (LLM plans, Python executes).")
    parser.add_argument("--workspace", type=Path, default=None, help="Project directory (default: current directory)")
    parser.add_argument("--provider", choices=("mock", "gemini", "openai", "anthropic", "openrouter", "opencode", "groq", "ollama"), help="AI provider; defaults to KODRA_PROVIDER")
    parser.add_argument("--model", help="Provider model override")
    parser.add_argument("--yes", action="store_true", help="Automatically approve low-risk steps; commands and existing-file edits still require confirmation")
    parser.add_argument("--task", help="Run a single task, then exit")
    parser.add_argument("--list-providers", action="store_true", help="List providers, configured models, and safe credential status")
    parser.add_argument("--version", action="version", version="Kodra 0.3.0")
    return parser


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    root = (args.workspace or Path.cwd()).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        print(f"Workspace is not a directory: {root}", file=sys.stderr)
        return 2
    settings.workspace_root = root
    if args.provider:
        settings.provider = args.provider
    if args.model:
        settings.model = args.model
    if args.list_providers:
        _print_provider_diagnostics()
        return 0
    provider = ProviderFactory.get_provider()
    provider.on_retry = lambda attempt, reason, delay: print(
        f"Retry {attempt}/2 after {reason}; waiting {delay:.1f}s..."
    )
    print(f"Kodra · {root} · provider: {provider.name}")
    if provider.name == "mock":
        print("Mock provider selected: deterministic test scaffolding only; no live model is connected.")
    active_status = next((item for item in ProviderFactory.diagnostics() if item["name"] == provider.name), None)
    if active_status and not active_status["configured"]:
        print(f"Provider credentials are missing. Run --list-providers or set the provider's API key environment variable.")
    if args.task:
        try:
            print(f"Task ID: {uuid.uuid4().hex[:10]}")
            return 0 if run_task(args.task, root, provider, [], assume_yes=args.yes) else 1
        except Exception as exc:
            print(f"Task failed: {exc}", file=sys.stderr)
            return 1
    print("Type a development request, /help, /status, /provider NAME, /key set|remove PROVIDER, or /quit.")
    conversation: list[str] = []
    task_history: list[dict[str, str]] = []
    while True:
        try:
            message = input("\nkodra> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            break
        if not message:
            continue
        if message in ("/quit", "/exit"):
            print("Goodbye.")
            break
        if message == "/help":
            print("Commands: /help, /status, /providers, /models, /history, /provider NAME [MODEL], /key set|remove PROVIDER, /quit.")
            continue
        if message == "/history":
            if not task_history:
                print("No tasks have run in this session.")
            for record in task_history[-20:]:
                print(f"  {record['id']} [{record['status']}] {record['task']}")
            continue
        if message == "/providers":
            _print_provider_diagnostics()
            continue
        if message == "/models":
            try:
                import httpx
                headers = {}
                if provider.name == "ollama":
                    url = f"{provider.host}/api/tags"
                elif provider.name == "gemini":
                    url = "https://generativelanguage.googleapis.com/v1beta/models"
                    headers["x-goog-api-key"] = provider.api_key
                elif provider.name == "anthropic":
                    url = "https://api.anthropic.com/v1/models"
                    headers.update({"x-api-key": provider.api_key, "anthropic-version": "2023-06-01"})
                else:
                    url = provider.base_url.rstrip("/") + "/models"
                    headers["Authorization"] = f"Bearer {provider.api_key}"
                response = httpx.get(url, headers=headers, timeout=10)
                response.raise_for_status()
                data = response.json()
                values = data.get("models", []) if provider.name == "ollama" else data.get("models", data.get("data", []))
                models = [item.get("name", item.get("id", "(unnamed)")) for item in values if isinstance(item, dict)]
                if not models:
                    print(f"{provider.name} returned no models.")
                for model_name in models:
                    print(f"  {model_name.removeprefix('models/')}")
            except Exception as exc:
                print(f"Could not list {provider.name} models: {exc}")
            continue
        if message == "/status":
            last = task_history[-1] if task_history else None
            task_status = f"{last['status']} ({last['id']})" if last else "idle"
            print(f"Workspace: {root}\nProvider: {provider.name}\nModel: {getattr(provider, 'model', 'default')}\nTask: {task_status}")
            continue
        if message.startswith("/key "):
            parts = message.split()
            if len(parts) != 3 or parts[1] not in {"set", "remove"}:
                print("Usage: /key set PROVIDER or /key remove PROVIDER")
                continue
            aliases = {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "openrouter": "OPENROUTER_API_KEY", "groq": "GROQ_API_KEY", "opencode": "OPENCODE_API_KEY"}
            name = parts[2].lower()
            if name not in aliases:
                print("Credential storage is supported for Gemini, OpenAI, Anthropic, OpenRouter, Groq, and OpenCode Zen.")
                continue
            try:
                from kodra.credentials import delete_credential, set_credential
                if parts[1] == "set":
                    secret = getpass.getpass(f"Enter {name} API key (input hidden): ")
                    set_credential(name, secret)
                    print(f"Saved {name} API key in Windows Credential Manager.")
                else:
                    removed = delete_credential(name)
                    print(f"Removed {name} API key." if removed else f"No stored {name} API key was found.")
            except Exception as exc:
                print(f"Credential operation failed: {exc}")
            continue
        if message.startswith("/provider "):
            parts = message.split(maxsplit=2)
            if len(parts) < 2:
                print("Usage: /provider NAME [MODEL]")
                continue
            name = parts[1]
            try:
                if len(parts) == 2:
                    settings.model = None
                provider = ProviderFactory.get_provider(name, model=parts[2] if len(parts) > 2 else None)
                provider.on_retry = lambda attempt, reason, delay: print(
                    f"Retry {attempt}/2 after {reason}; waiting {delay:.1f}s..."
                )
                settings.provider = name
                print(f"Provider set to {provider.name}.")
                if provider.name == "ollama":
                    available, detail = provider.check_connectivity()
                    print(detail)
            except Exception as exc:
                print(f"Could not select provider: {exc}")
            continue
        try:
            task_id = uuid.uuid4().hex[:10]
            print(f"Task ID: {task_id}")
            succeeded = run_task(message, root, provider, conversation, assume_yes=args.yes)
            task_history.append({"id": task_id, "task": message, "status": "verified" if succeeded else "incomplete"})
            conversation.append(f"User: {message}")
            conversation.append(f"Kodra: {'completed and verified' if succeeded else 'could not complete; see failure details above'}")
        except KeyboardInterrupt:
            print("Task interrupted by user.")
            conversation.append(f"User: {message}")
            conversation.append("Kodra: task interrupted before completion")
            task_history.append({"id": uuid.uuid4().hex[:10], "task": message, "status": "interrupted"})
        except TaskPlanningError as exc:
            print(f"Task failed during planning: {exc}")
            conversation.extend((f"User: {message}", "Kodra: provider failed before a plan was generated"))
            task_history.append({"id": task_id, "task": message, "status": "failed during planning"})
        except Exception as exc:
            print(f"Kodra error: {exc}", file=sys.stderr)
            conversation.append(f"User: {message}")
            conversation.append(f"Kodra: task failed ({type(exc).__name__})")
            task_history.append({"id": uuid.uuid4().hex[:10], "task": message, "status": "failed"})
    return 0


def _print_provider_diagnostics() -> None:
    for item in ProviderFactory.diagnostics():
        if item["mode"] == "test-only":
            availability = "test-only; no live model"
        elif item["mode"] == "local":
            provider = ProviderFactory.get_provider("ollama")
            available, detail = provider.check_connectivity()
            availability = detail
        else:
            availability = "credentials configured; connection not probed" if item["configured"] else "missing credentials"
        print(f"  {item['name']}: {availability}; model {item['model']}")


if __name__ == "__main__":
    raise SystemExit(main())
