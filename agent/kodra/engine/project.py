"""Bounded project discovery and task-relevant source selection."""
import ast
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List

from kodra.engine.filesystem import FileSystemEngine


SOURCE_SUFFIXES = {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".dart", ".go", ".rs", ".java", ".rb", ".php", ".css", ".html"}
SAFE_MANIFESTS = {"pyproject.toml", "requirements.txt", "package.json", "go.mod", "Cargo.toml", "Gemfile", "composer.json", "pubspec.yaml"}
CONFIG_NAMES = {"pytest.ini", "tox.ini", "mypy.ini", "ruff.toml", ".ruff.toml", "tsconfig.json", "vite.config.ts", "vite.config.js", "webpack.config.js", "next.config.js", "next.config.ts", "analysis_options.yaml", "Dockerfile", "Makefile", ".github/workflows"}
SECRET_NAMES = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519"}
SECRET_ASSIGNMENT = re.compile(
    r"(?im)(\b(?:api[_-]?key|secret|token|password|passwd|client[_-]?secret)\b\s*[:=]\s*)(?:(['\"])(.*?)\2|([^\s,'\";#]+))",
)
BEARER_CREDENTIAL = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}")
KNOWN_TOKEN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{16,})\b"
)


def _quote_argument(argument: str) -> str:
    return subprocess.list2cmdline([argument]) if os.name == "nt" else shlex.quote(argument)


def _redact(text: str) -> str:
    def redact_assignment(match):
        quote = match.group(2) or ""
        return f"{match.group(1)}{quote}[REDACTED]{quote}"

    text = SECRET_ASSIGNMENT.sub(redact_assignment, text)
    text = re.sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", "[REDACTED PRIVATE KEY]", text, flags=re.DOTALL)
    text = BEARER_CREDENTIAL.sub(r"\1[REDACTED]", text)
    text = KNOWN_TOKEN.sub("[REDACTED_CREDENTIAL]", text)
    return text


class ProjectInspector:
    def __init__(self, root: Path, fs: FileSystemEngine):
        self.root = root.resolve()
        self.fs = fs

    def inspect(self, task: str, recent_conversation: Iterable[str] = ()) -> Dict[str, Any]:
        files = self.fs.list_files(limit=2000)
        files = [name for name in files if not self._is_generated_artifact(name)]
        names = {Path(item).name for item in files}
        languages: Dict[str, int] = {}
        suffix_language = {".py": "Python", ".pyi": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".dart": "Dart", ".go": "Go", ".rs": "Rust", ".java": "Java", ".rb": "Ruby", ".php": "PHP"}
        for name in files:
            lang = suffix_language.get(Path(name).suffix.lower())
            if lang:
                languages[lang] = languages.get(lang, 0) + 1
        manifests = self._read_named_files(files, SAFE_MANIFESTS, 12000)
        if any(name in manifests for name in ("pyproject.toml", "requirements.txt")):
            languages.setdefault("Python", 0)
        if "package.json" in manifests:
            languages.setdefault("JavaScript", 0)
        if "go.mod" in manifests:
            languages.setdefault("Go", 0)
        if "pubspec.yaml" in manifests:
            languages.setdefault("Dart", 0)
        frameworks = self._frameworks(manifests)
        tests = [name for name in files if self._is_test(name)][:80]
        entrypoints = [name for name in files if self._is_entrypoint(name)][:40]
        configs = [name for name in files if Path(name).name in CONFIG_NAMES or ".github/workflows/" in name][:80]
        selected = self._select_sources(task, files, entrypoints, tests)
        source_excerpts = {}
        remaining = 44000
        for filename in selected:
            if remaining <= 0:
                break
            try:
                text = self.fs.read_file(filename)
            except (OSError, UnicodeError, ValueError):
                continue
            limit = min(9000, remaining)
            excerpt = text[:limit]
            if filename.endswith(".py"):
                symbols = self._python_symbols(text)
                if symbols:
                    excerpt = f"# Symbols: {', '.join(symbols[:80])}\n" + excerpt
            source_excerpts[filename] = _redact(excerpt)
            remaining -= len(excerpt)
        directories = sorted({str(Path(f).parent).replace(".", "", 1).strip("/\\") for f in files if Path(f).parent != Path(".")})[:100]
        verification_commands = self._verification_commands(files, manifests, tests, frameworks)
        return {
            "project_name": self.root.name,
            "workspace_root": str(self.root),
            "project_files": files[:800],
            "project_directories": directories,
            "languages": languages,
            "tech_stack": list(dict.fromkeys(list(languages) + frameworks)),
            "frameworks": frameworks,
            "entry_points": entrypoints,
            "test_files": tests,
            "configuration_files": configs,
            "dependency_files": manifests,
            "relevant_source_files": selected,
            "source_excerpts": source_excerpts,
            "verification_commands": verification_commands,
            "recent_conversation": list(recent_conversation)[-8:],
        }

    def _read_named_files(self, files: List[str], allow: set[str], per_file: int) -> Dict[str, str]:
        result = {}
        for filename in files:
            if Path(filename).name in allow and Path(filename).name not in SECRET_NAMES:
                try:
                    result[filename] = _redact(self.fs.read_file(filename)[:per_file])
                except (OSError, UnicodeError, ValueError):
                    pass
        return result

    @staticmethod
    def _is_generated_artifact(path: str) -> bool:
        normalized = path.replace("\\", "/").lower()
        return (
            "/ephemeral/" in f"/{normalized}/"
            or Path(normalized).name == "generatedpluginregistrant.java"
            or "/.generated/" in f"/{normalized}/"
        )

    @staticmethod
    def _is_test(path: str) -> bool:
        parts = Path(path).parts
        name = Path(path).name.lower()
        return "tests" in parts or "test" in parts or name.startswith("test_") or ".test." in name or ".spec." in name

    @staticmethod
    def _is_entrypoint(path: str) -> bool:
        name = Path(path).name.lower()
        return name in {"main.py", "app.py", "__main__.py", "manage.py", "server.py", "index.js", "index.ts", "main.go", "main.rs", "main.dart"} or path in {"src/main.ts", "src/main.tsx", "src/index.tsx", "lib/main.dart", "app/page.tsx", "pages/index.tsx"}

    def _select_sources(self, task: str, files: List[str], entrypoints: List[str], tests: List[str]) -> List[str]:
        source_files = [name for name in files if Path(name).suffix.lower() in SOURCE_SUFFIXES and Path(name).name not in SECRET_NAMES]
        framework_terms = {"flutter", "dart", "react", "typescript", "javascript", "nextjs", "nodejs", "python", "golang", "go"}
        terms = {t.lower() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", task)} - framework_terms
        scored = []
        scan_budget = 8 * 1024 * 1024
        for path in source_files[:500]:
            score = 0
            lower = path.lower()
            score += sum(3 for term in terms if term in lower)
            if path in entrypoints:
                score += 2
            if path in tests and any(x in " ".join(terms) for x in ("test", "fix", "bug", "verify")):
                score += 2
            try:
                source_path = self.fs.resolve_safe(path)
                file_size = source_path.stat().st_size
                if file_size > 250000 or file_size > scan_budget:
                    continue
                content = self.fs.read_file(path)
                lowered_content = content.lower()
                score += min(12, sum(1 for term in terms if term in lowered_content))
                scan_budget -= file_size
            except (OSError, UnicodeError, ValueError):
                continue
            scored.append((score, path))
        scored.sort(key=lambda item: (-item[0], item[1]))
        chosen = [path for score, path in scored if score > 0][:6]
        for candidate in (entrypoints[:2] + tests[:2]):
            if candidate in source_files and candidate not in chosen and len(chosen) < 8:
                chosen.append(candidate)
        return chosen[:8]

    @staticmethod
    def _python_symbols(content: str) -> List[str]:
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return []
        return [f"{type(node).__name__} {node.name}" for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]

    @staticmethod
    def _frameworks(manifests: Dict[str, str]) -> List[str]:
        text = "\n".join(manifests.values()).lower()
        known = [("fastapi", "FastAPI"), ("django", "Django"), ("flask", "Flask"), ("pytest", "pytest"), ("react", "React"), ("next", "Next.js"), ("vite", "Vite"), ("express", "Express"), ("vue", "Vue"), ("angular", "Angular"), ("gin-gonic", "Gin"), ("fiber", "Fiber")]
        frameworks = [label for marker, label in known if marker in text]
        if "flutter:" in text or "sdk: flutter" in text:
            frameworks.append("Flutter")
        return frameworks

    def _verification_commands(self, files: List[str], manifests: Dict[str, str], tests: List[str], frameworks: List[str]) -> List[Dict[str, str]]:
        checks: List[Dict[str, str]] = []
        if "Flutter" in frameworks:
            if shutil.which("flutter") and (self.root / ".dart_tool" / "package_config.json").exists():
                checks.append({"command": "flutter analyze", "title": "Analyze Flutter project"})
                if any(path.startswith("test/") or "/test/" in path for path in tests) and (self.root / ".dart_tool" / "package_config.json").exists():
                    checks.append({"command": "flutter test", "title": "Run Flutter tests"})
        elif "pubspec.yaml" in manifests and shutil.which("dart") and (self.root / ".dart_tool" / "package_config.json").exists():
            checks.append({"command": "dart analyze", "title": "Analyze Dart project"})
            if any(path.startswith("test/") or "/test/" in path for path in tests) and re.search(r"(?m)^\s+test\s*:", manifests["pubspec.yaml"]):
                checks.append({"command": "dart test", "title": "Run Dart tests"})

        if any(Path(path).suffix == ".go" for path in files) and "go.mod" in manifests and shutil.which("go"):
            checks.extend([
                {"command": "go test ./...", "title": "Run Go tests"},
                {"command": "go vet ./...", "title": "Run Go vet"},
            ])

        package = None
        try:
            package = json.loads(manifests.get("package.json", "{}"))
        except json.JSONDecodeError:
            pass
        if isinstance(package, dict) and shutil.which("npm"):
            scripts = package.get("scripts", {})
            if isinstance(scripts, dict) and (self.root / "node_modules").is_dir():
                for script, title in (("lint", "Run project lint"), ("typecheck", "Run TypeScript checks"), ("test", "Run project tests"), ("build", "Build project")):
                    if script in scripts:
                        checks.append({"command": f"npm run {script}", "title": title})
        if shutil.which("node") and not checks:
            javascript = [path for path in files if Path(path).suffix.lower() in {".js", ".mjs", ".cjs"} and not self._is_test(path)]
            if javascript:
                checks.append({"command": "node --check " + " ".join(_quote_argument(path) for path in javascript[:4]), "title": "Syntax check JavaScript files"})

        if any(Path(path).suffix == ".py" for path in files) and tests and (importlib.util.find_spec("pytest") or (self.root / ".venv" / "Scripts" / "python.exe").exists()):
            checks.append({"command": "python -m pytest -q", "title": "Run Python tests"})
        elif any(Path(path).suffix == ".py" for path in files) and "pyproject.toml" in manifests:
            if "[tool.ruff" in manifests["pyproject.toml"] and shutil.which("ruff"):
                checks.append({"command": "ruff check .", "title": "Run Ruff"})
        return checks[:5]
