from pathlib import Path

import pytest

from kodra.engine.filesystem import FileSystemEngine
from kodra.engine.project import ProjectInspector, _redact
from kodra.engine.runner import PlanRunner
from kodra.models.plan import ExecutionPlan, OperationType, PlanStep, StepStatus
from kodra.providers.gemini_provider import GeminiProvider
from kodra.providers.openai_provider import OpenAIProvider
from kodra.providers.anthropic_provider import AnthropicProvider
from kodra.providers.openrouter_provider import OpenRouterProvider
from kodra.providers.ollama_provider import OllamaProvider
from kodra.providers.factory import ProviderFactory
from kodra.config import settings
from kodra.security.policy import SecurityPolicy
from kodra.cli import add_verification_step, run_task


class ScriptedProvider:
    name = "fixture"

    def __init__(self, plans, repairs=()):
        self.plans = list(plans)
        self.repairs = list(repairs)
        self.contexts = []
        self.failures = []

    def generate_plan(self, task, context):
        self.contexts.append(context)
        return self.plans.pop(0)

    def analyze_failure(self, task, step, error_output, context):
        self.failures.append((step, error_output, context))
        return self.repairs.pop(0)


def test_replace_text_changes_only_unique_fragment(tmp_path: Path):
    target = tmp_path / "module.py"
    target.write_text("def value():\n    return 1\n\nKEEP = True\n", encoding="utf-8")
    fs = FileSystemEngine(tmp_path)
    fs.replace_text("module.py", "    return 1", "    return 2")
    assert target.read_text(encoding="utf-8") == "def value():\n    return 2\n\nKEEP = True\n"
    with pytest.raises(ValueError, match="found 0"):
        fs.replace_text("module.py", "    return 1", "    return 3")
    with pytest.raises(ValueError, match="found"):
        fs.replace_text("module.py", "e", "x")


def test_project_context_redacts_common_credentials():
    source = (
        'GITHUB_TOKEN = "ghp_abcdefghijklmnopqrstuvwxyz1234567890"\n'
        'header = "Bearer abcdefghijklmnopqrstuvwxyz123456"\n'
        'AWS_ACCESS_KEY = "AKIA1234567890ABCDEF"\n'
    )
    redacted = _redact(source)
    assert "ghp_abcdefghijklmnopqrstuvwxyz1234567890" not in redacted
    assert "Bearer abcdefghijklmnopqrstuvwxyz123456" not in redacted
    assert "AKIA1234567890ABCDEF" not in redacted


def test_plan_gets_test_verification_when_model_omits_it():
    plan = _plan("change source", [PlanStep(
        title="Change source", operation=OperationType.MODIFY_FILE, path="src.py", content="value = 2",
    )])
    add_verification_step(plan, {"tech_stack": ["Python"], "test_files": ["tests/test_src.py"]})
    assert plan.steps[-1].operation == OperationType.RUN_COMMAND
    assert plan.steps[-1].command == "python -m pytest -q"


def test_task_is_incomplete_when_verification_is_declined(tmp_path: Path, monkeypatch):
    responses = iter(["y", "n"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(responses))
    plan = _plan("create source", [
        PlanStep(title="Create source", operation=OperationType.CREATE_FILE, path="src.py", content="value = 1"),
        PlanStep(title="Verify", operation=OperationType.RUN_COMMAND, command="python -m compileall -q src.py", requires_approval=True),
    ])
    provider = ScriptedProvider([plan])
    assert not run_task("create source", tmp_path, provider, [], assume_yes=False)
    assert (tmp_path / "src.py").exists()


def test_runner_executes_exact_replacement_and_preserves_other_code(tmp_path: Path):
    target = tmp_path / "app.py"
    target.write_text("def add(a, b):\n    return a + b\n\ndef keep():\n    return 'untouched'\n", encoding="utf-8")
    step = PlanStep(
        id="edit", title="Update add", operation=OperationType.REPLACE_TEXT, path="app.py",
        search_text="    return a + b", replacement_text="    return a + b + 1", requires_approval=True,
    )
    plan = ExecutionPlan(task="change add", summary="change add", steps=[step])
    result = PlanRunner(tmp_path).execute_plan(plan, approved_step_ids={step.id})
    assert result.success
    content = target.read_text(encoding="utf-8")
    assert "return a + b + 1" in content
    assert "return 'untouched'" in content


def test_project_inspector_finds_relevant_source_tests_and_stack(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["fastapi"]', encoding="utf-8")
    (tmp_path / "app.py").write_text("TOKEN = 'top secret value'\nclass Cart:\n    def add_item(self, item):\n        pass\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text("def test_cart():\n    assert True\n", encoding="utf-8")
    (tmp_path / ".env").write_text("API_KEY=never-read", encoding="utf-8")
    context = ProjectInspector(tmp_path, FileSystemEngine(tmp_path)).inspect("add item to cart")
    assert "Python" in context["languages"]
    assert "FastAPI" in context["frameworks"]
    assert "test_app.py" in context["test_files"]
    assert "app.py" in context["relevant_source_files"]
    assert "Cart" in context["source_excerpts"]["app.py"]
    assert "top secret value" not in str(context)
    assert "API_KEY" not in str(context)


def test_inspector_discovers_flutter_checks_without_running_dependency_install(tmp_path: Path, monkeypatch):
    (tmp_path / "pubspec.yaml").write_text(
        "name: sample_app\ndependencies:\n  flutter:\n    sdk: flutter\ndev_dependencies:\n  flutter_test:\n    sdk: flutter\n",
        encoding="utf-8",
    )
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "main.dart").write_text("void main() {}\n", encoding="utf-8")
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "widget_test.dart").write_text("void main() {}\n", encoding="utf-8")
    (tmp_path / ".dart_tool").mkdir()
    (tmp_path / ".dart_tool" / "package_config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("kodra.engine.project.shutil.which", lambda name: "flutter.bat" if name == "flutter" else None)
    context = ProjectInspector(tmp_path, FileSystemEngine(tmp_path)).inspect("change home screen")
    assert "Dart" in context["languages"]
    assert "Flutter" in context["frameworks"]
    assert "lib/main.dart" in context["entry_points"]
    assert [item["command"] for item in context["verification_commands"]] == ["flutter analyze", "flutter test"]


def test_inspector_discovers_react_next_package_scripts(tmp_path: Path, monkeypatch):
    (tmp_path / "package.json").write_text(
        '{"dependencies":{"react":"*","next":"*"},"devDependencies":{"typescript":"*"},'
        '"scripts":{"lint":"next lint","typecheck":"tsc --noEmit","test":"vitest run","build":"next build"}}',
        encoding="utf-8",
    )
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "page.tsx").write_text("export default function Page(){return <main/>}\n", encoding="utf-8")
    monkeypatch.setattr("kodra.engine.project.shutil.which", lambda name: "npm.cmd" if name == "npm" else None)
    context = ProjectInspector(tmp_path, FileSystemEngine(tmp_path)).inspect("update page component")
    assert "TypeScript" in context["languages"]
    assert "React" in context["frameworks"]
    assert "Next.js" in context["frameworks"]
    assert [item["command"] for item in context["verification_commands"]] == [
        "npm run lint", "npm run typecheck", "npm run test", "npm run build",
    ]


def test_gemini_structured_plan_auth_and_retry_without_key_in_url(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": {"message": "temporarily unavailable"}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"task":"Add helper","summary":"Add helper","steps":[{"operation":"replace_text","path":"app.py","search_text":"old","replacement_text":"new"}]}'}]}}]})

    import httpx
    from unittest.mock import patch
    real_client = httpx.Client

    def make_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("kodra.providers.http.time.sleep", lambda _: None)
    with patch("kodra.providers.gemini_provider.httpx.Client", side_effect=make_client):
        plan = GeminiProvider(api_key="secret-test-key", model="chosen-model").generate_plan(
            "Add helper", {"source_excerpts": {"app.py": "def helper(): pass"}}
        )
    assert len(calls) == 2
    assert "secret-test-key" not in str(calls[0].url)
    assert calls[0].headers["x-goog-api-key"] == "secret-test-key"
    assert "chosen-model:generateContent" in str(calls[0].url)
    request_body = calls[0].content.decode("utf-8")
    assert '"responseMimeType":"application/json"' in request_body
    assert '"temperature"' not in request_body
    assert plan.steps[0].operation == OperationType.REPLACE_TEXT
    assert plan.steps[0].search_text == "old"
    assert "source_excerpts" in request_body


def test_gemini_missing_key_fails_without_network():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiProvider(api_key="").chat("hello", {})


def test_provider_factory_selects_gemini_and_configured_model(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "configured-secret")
    monkeypatch.setattr(settings, "model", "gemini-test-model")
    provider = ProviderFactory.get_provider("gemini")
    assert isinstance(provider, GeminiProvider)
    assert provider.model == "gemini-test-model"
    assert provider.api_key == "configured-secret"


def test_provider_factory_selects_openrouter_without_mock_fallback(monkeypatch):
    monkeypatch.setattr(settings, "openrouter_api_key", "router-secret")
    monkeypatch.setattr(settings, "model", "google/gemini-3.8-flash")
    provider = ProviderFactory.get_provider("openrouter")
    assert isinstance(provider, OpenRouterProvider)
    assert provider.name == "openrouter"
    assert provider.model == "google/gemini-3.8-flash"
    assert provider.api_key == "router-secret"


def test_opencode_zen_uses_documented_compatible_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "opencode_api_key", "zen-secret")
    provider = ProviderFactory.get_provider("opencode", model="mimo-v2.5-free")
    assert provider.name == "opencode"
    assert provider.model == "mimo-v2.5-free"
    assert provider.base_url == "https://opencode.ai/zen/v1"
    assert provider.api_key == "zen-secret"


def test_provider_environment_key_overrides_persisted_key(monkeypatch):
    from kodra.providers import factory

    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.setenv("GEMINI_API_KEY", "environment-key")
    monkeypatch.setattr(factory, "get_credential", lambda _provider: "stored-key")
    assert ProviderFactory.get_provider("gemini").api_key == "environment-key"


def test_provider_loads_stored_key_when_environment_is_missing(monkeypatch):
    from kodra.providers import factory

    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(factory, "get_credential", lambda name: "stored-key" if name == "gemini" else None)
    assert ProviderFactory.get_provider("gemini").api_key == "stored-key"


def test_context_rendering_respects_budget_and_keeps_relevant_sources():
    from kodra.providers.parser import estimate_tokens, render_project_context

    context = {
        "project_files": [f"src/file_{i}.py" for i in range(1000)],
        "project_directories": [f"src/dir_{i}" for i in range(100)],
        "relevant_source_files": ["src/critical.py"],
        "source_excerpts": {"src/critical.py": "def feature(): return 42\n" * 80},
        "dependency_files": {"pyproject.toml": "[project]"},
    }
    rendered = render_project_context(context, max_tokens=1800)
    assert estimate_tokens(rendered) <= 1800
    assert "src/critical.py" in rendered
    assert "feature" in rendered


@pytest.mark.parametrize("provider_kind", ["openai", "openrouter", "anthropic", "ollama"])
def test_provider_adapters_make_structured_requests_through_mock_transport(provider_kind):
    import httpx
    from unittest.mock import patch

    plan_json = '{"task":"change value","summary":"change it","steps":[{"operation":"replace_text","path":"app.py","search_text":"old","replacement_text":"new"}]}'
    requests = []

    def handler(request):
        requests.append(request)
        if provider_kind in ("openai", "openrouter"):
            body = {"choices": [{"message": {"content": plan_json}}]}
        elif provider_kind == "anthropic":
            body = {"content": [{"type": "text", "text": plan_json}]}
        else:
            body = {"response": plan_json}
        return httpx.Response(200, json=body)

    real_client = httpx.Client

    def make_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    providers = {
        "openai": OpenAIProvider("openai-secret", model="test-model"),
        "openrouter": OpenRouterProvider("router-secret", model="vendor/model"),
        "anthropic": AnthropicProvider("anthropic-secret", model="test-model"),
        "ollama": OllamaProvider(host="http://localhost:11434", model="test-model"),
    }
    with patch("httpx.Client", side_effect=make_client):
        plan = providers[provider_kind].generate_plan("change value", {"source_excerpts": {"app.py": "old"}})
    assert plan.steps[0].operation == OperationType.REPLACE_TEXT
    assert len(requests) == 1
    request = requests[0]
    if provider_kind == "openrouter":
        assert request.url.host == "openrouter.ai"
        assert request.headers["authorization"] == "Bearer router-secret"
        assert request.headers["x-title"] == "Kodra"
        assert "router-secret" not in str(request.url)
    elif provider_kind == "openai":
        assert request.headers["authorization"] == "Bearer openai-secret"
    elif provider_kind == "anthropic":
        assert request.headers["x-api-key"] == "anthropic-secret"
    else:
        assert request.url.path.endswith("/api/generate")


def test_gemini_network_failures_retry_with_a_bounded_limit(monkeypatch):
    import httpx
    from unittest.mock import patch
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ConnectTimeout("network timeout", request=request)

    real_client = httpx.Client

    def make_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("kodra.providers.http.time.sleep", lambda _: None)
    with patch("kodra.providers.gemini_provider.httpx.Client", side_effect=make_client):
        with pytest.raises(RuntimeError, match="after 3 attempts") as error:
            GeminiProvider(api_key="not-for-logs").chat("hello", {})
    assert len(calls) == 3
    assert "not-for-logs" not in str(error.value)


@pytest.mark.parametrize(("status", "body", "expected"), [
    (401, "{\"error\":{\"message\":\"bad API key\"}}", "authentication failed"),
    (403, "{\"error\":{\"message\":\"project blocked\"}}", "project blocked"),
    (404, "{\"error\":{\"message\":\"model missing\"}}", "model missing"),
    (503, "{\"error\":{\"message\":\"backend overloaded\"}}", "backend overloaded"),
])
def test_provider_http_errors_preserve_status_and_provider_message(status, body, expected):
    import httpx
    from kodra.providers.http import ProviderRequestError, post_with_retry

    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, text=body, headers={"content-type": "application/json"})
    ))
    with client, pytest.raises(ProviderRequestError) as error:
        post_with_retry(client, "https://provider.invalid", "Test provider", attempts=1)
    assert f"HTTP {status}" in str(error.value)
    assert expected in str(error.value)


def test_provider_http_retry_after_is_respected(monkeypatch):
    import httpx
    from kodra.providers.http import post_with_retry

    calls = []
    delays = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("kodra.providers.http.time.sleep", delays.append)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert post_with_retry(client, "https://provider.invalid", "Test provider").status_code == 200
    assert delays == [2.0]
    assert len(calls) == 2


def test_ollama_connectivity_checks_installed_model(monkeypatch):
    import httpx

    monkeypatch.setattr("httpx.get", lambda *args, **kwargs: httpx.Response(
        200, json={"models": [{"name": "qwen2.5-coder:7b"}]}, request=httpx.Request("GET", args[0])
    ))
    provider = OllamaProvider(model="qwen2.5-coder:7b")
    assert provider.check_connectivity() == (True, "Ollama reachable; model 'qwen2.5-coder:7b' is installed.")
    missing = OllamaProvider(model="llama3")
    assert "not installed" in missing.check_connectivity()[1]


def _plan(task, steps):
    return ExecutionPlan(task=task, summary=task, steps=steps)


def test_realistic_create_modify_bugfix_and_failure_repair_loop(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _prompt: "y")
    app_initial = "def add(a, b):\n    return a + b\n"
    test_initial = "from calculator import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    provider = ScriptedProvider([
        _plan("create calculator", [
            PlanStep(title="Create calculator", operation="create_file", path="calculator.py", content=app_initial),
            PlanStep(title="Add tests", operation="create_file", path="test_calculator.py", content=test_initial),
            PlanStep(title="Run tests", operation="run_command", command="python -m pytest -q", requires_approval=True),
        ]),
        _plan("add multiplication feature", [
            PlanStep(title="Add multiply", operation="replace_text", path="calculator.py", search_text=app_initial,
                     replacement_text=app_initial + "\ndef multiply(a, b):\n    return a * b\n"),
            PlanStep(title="Test multiply", operation="replace_text", path="test_calculator.py", search_text="    assert add(2, 3) == 5\n",
                     replacement_text="    assert add(2, 3) == 5\n    from calculator import multiply\n    assert multiply(3, 4) == 12\n"),
            PlanStep(title="Run tests", operation="run_command", command="python -m pytest -q", requires_approval=True),
        ]),
        _plan("fix multiply bug", [
            PlanStep(title="Fix multiply", operation="replace_text", path="calculator.py",
                     search_text="def multiply(a, b):\n    return a + b\n",
                     replacement_text="def multiply(a, b):\n    return a * b\n", requires_approval=True),
            PlanStep(title="Run tests", operation="run_command", command="python -m pytest -q", requires_approval=True),
        ]),
        _plan("run and repair failing tests", [
            PlanStep(title="Run tests", operation="run_command", command="python -m pytest -q", requires_approval=True),
        ]),
    ], repairs=[_plan("repair multiply", [
        PlanStep(title="Repair multiplication", operation="replace_text", path="calculator.py",
                 search_text="def multiply(a, b):\n    return a + b\n",
                 replacement_text="def multiply(a, b):\n    return a * b\n", requires_approval=True),
        PlanStep(title="Re-run tests", operation="run_command", command="python -m pytest -q", requires_approval=True),
    ])])

    assert run_task("create calculator", tmp_path, provider, [], assume_yes=True)
    assert run_task("add multiplication feature", tmp_path, provider, ["User: create calculator"], assume_yes=True)
    assert "multiply" in (tmp_path / "calculator.py").read_text(encoding="utf-8")

    # Inject a realistic regression, then ask Kodra to correct it.
    target = tmp_path / "calculator.py"
    target.write_text(target.read_text(encoding="utf-8").replace("return a * b", "return a + b"), encoding="utf-8")
    assert run_task("fix multiply bug", tmp_path, provider, [], assume_yes=True)
    target.write_text(target.read_text(encoding="utf-8").replace("return a * b", "return a + b"), encoding="utf-8")
    assert run_task("run and repair failing tests", tmp_path, provider, [], assume_yes=True)
    output = capsys.readouterr().out.lower()
    assert "attempting repair 1/2" in output
    assert len(provider.failures) == 1
    assert "multiply" in (tmp_path / "calculator.py").read_text(encoding="utf-8")
    assert "return a * b" in (tmp_path / "calculator.py").read_text(encoding="utf-8")
    assert "source_excerpts" in provider.contexts[1]
    assert any("calculator.py" in ctx["relevant_source_files"] for ctx in provider.contexts[1:])
    assert any("User: create calculator" in ctx["recent_conversation"] for ctx in provider.contexts[1:])


def test_real_node_project_feature_is_applied_and_verified(tmp_path: Path, monkeypatch):
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    monkeypatch.setattr("builtins.input", lambda _prompt: "y")
    (tmp_path / "package.json").write_text('{"name":"sample","scripts":{"test":"node --test"}}', encoding="utf-8")
    index = "function add(a, b) { return a + b; }\nmodule.exports = { add };\n"
    tests = (
        'const test = require("node:test");\n'
        'const assert = require("node:assert/strict");\n'
        'const { add } = require("../index");\n'
        'test("add", () => assert.equal(add(2, 3), 5));\n'
    )
    provider = ScriptedProvider([
        _plan("create JS module", [
            PlanStep(title="Create module", operation="create_file", path="index.js", content=index),
            PlanStep(title="Create tests", operation="create_file", path="test/index.test.js", content=tests),
            PlanStep(title="Run Node tests", operation="run_command", command="node --test", requires_approval=True),
        ]),
        _plan("add multiply", [
            PlanStep(title="Add multiply", operation="replace_text", path="index.js",
                     search_text=index, replacement_text="function add(a, b) { return a + b; }\nfunction multiply(a, b) { return a * b; }\nmodule.exports = { add, multiply };\n"),
            PlanStep(title="Add multiply test", operation="replace_text", path="test/index.test.js",
                     search_text='const { add } = require("../index");\ntest("add", () => assert.equal(add(2, 3), 5));\n',
                     replacement_text='const { add, multiply } = require("../index");\ntest("add", () => assert.equal(add(2, 3), 5));\ntest("multiply", () => assert.equal(multiply(3, 4), 12));\n'),
            PlanStep(title="Run Node tests", operation="run_command", command="node --test", requires_approval=True),
        ]),
    ])
    assert run_task("create JS module", tmp_path, provider, [], assume_yes=True)
    assert run_task("add multiply", tmp_path, provider, ["User: create JS module"], assume_yes=True)
    assert subprocess.run(["node", "--test"], cwd=tmp_path, capture_output=True, text=True).returncode == 0
    assert "multiply" in (tmp_path / "index.js").read_text(encoding="utf-8")
