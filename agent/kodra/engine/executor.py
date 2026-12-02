import os
import signal
import shutil
import subprocess
import shlex
import sys
import time
from pathlib import Path
from typing import Dict, Optional, Tuple


class CommandExecutionResult:
    def __init__(
        self,
        command: str,
        exit_code: int,
        stdout: str,
        stderr: str,
        duration_ms: float,
        timed_out: bool = False,
        interrupted: bool = False,
    ):
        self.command = command
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.duration_ms = duration_ms
        self.timed_out = timed_out
        self.interrupted = interrupted

    @property
    def success(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @property
    def combined_output(self) -> str:
        out = self.stdout.strip()
        err = self.stderr.strip()
        if out and err:
            return f"{out}\n{err}"
        return out or err or ""


class CommandExecutor:
    def __init__(self, workspace_root: Path, default_timeout: int = 45):
        self.workspace_root = workspace_root.resolve()
        self.default_timeout = default_timeout

    def _sanitize_output(self, text: str) -> str:
        """Strips likely secrets and tokens from output."""
        sensitive_keys = [
            os.environ.get("OPENAI_API_KEY"),
            os.environ.get("ANTHROPIC_API_KEY"),
            os.environ.get("GEMINI_API_KEY"),
            os.environ.get("GROQ_API_KEY"),
            os.environ.get("OPENROUTER_API_KEY"),
        ]
        sensitive_keys.extend(
            value for name, value in os.environ.items()
            if any(marker in name.upper() for marker in ("API_KEY", "ACCESS_TOKEN", "CLIENT_SECRET", "PASSWORD"))
        )
        sanitized = text
        for secret in sensitive_keys:
            if secret and len(secret) > 8:
                sanitized = sanitized.replace(secret, "[REDACTED_SECRET]")
        return sanitized

    def execute(
        self,
        command: str,
        timeout: Optional[int] = None,
        env_overrides: Optional[Dict[str, str]] = None,
    ) -> CommandExecutionResult:
        """
        Executes a command inside the workspace_root.
        Captures stdout, stderr, exit code, and execution time.
        """
        timeout = timeout or self.default_timeout
        start_time = time.perf_counter()

        env = os.environ.copy()
        if env_overrides:
            env.update(env_overrides)

        # Prefer the project's virtual environment; otherwise use Kodra's active
        # interpreter to avoid Windows Store aliases and unrelated PATH Python.
        command_to_run = command
        use_shell = True
        try:
            parts = shlex.split(command, posix=True)
        except ValueError:
            parts = []
        # Preserve shell semantics for approved compound commands such as
        # ``python -m pytest && python -m compileall``. Rewriting those to an
        # argv process would pass operators literally to Python.
        has_shell_operators = self._has_shell_operators(command)
        if (parts and not has_shell_operators
                and Path(parts[0]).name.lower() in {"python", "python.exe", "python3", "python3.exe"}):
            project_python = self._project_python()
            parts[0] = project_python
            command_to_run = parts
            use_shell = False

        try:
            popen_options = {}
            if os.name == "nt":
                popen_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                popen_options["start_new_session"] = True
            process = subprocess.Popen(
                command_to_run,
                cwd=str(self.workspace_root),
                shell=use_shell,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                **popen_options,
            )

            try:
                stdout, stderr = process.communicate(timeout=timeout)
                duration_ms = (time.perf_counter() - start_time) * 1000.0
                return CommandExecutionResult(
                    command=command,
                    exit_code=process.returncode,
                    stdout=self._sanitize_output(stdout),
                    stderr=self._sanitize_output(stderr),
                    duration_ms=round(duration_ms, 2),
                    timed_out=False,
                )
            except subprocess.TimeoutExpired:
                self._kill_process_tree(process)
                stdout, stderr = process.communicate()
                duration_ms = (time.perf_counter() - start_time) * 1000.0
                return CommandExecutionResult(
                    command=command,
                    exit_code=-1,
                    stdout=self._sanitize_output(stdout),
                    stderr=f"Command timed out after {timeout} seconds.\n{self._sanitize_output(stderr)}",
                    duration_ms=round(duration_ms, 2),
                    timed_out=True,
                )
            except KeyboardInterrupt:
                self._kill_process_tree(process)
                process.communicate()
                duration_ms = (time.perf_counter() - start_time) * 1000.0
                return CommandExecutionResult(
                    command=command,
                    exit_code=-1,
                    stdout="",
                    stderr="Command interrupted by user.",
                    duration_ms=round(duration_ms, 2),
                    interrupted=True,
                )

        except Exception as exc:
            duration_ms = (time.perf_counter() - start_time) * 1000.0
            return CommandExecutionResult(
                command=command,
                exit_code=-1,
                stdout="",
                stderr=str(exc),
                duration_ms=round(duration_ms, 2),
                timed_out=False,
            )

    def _project_python(self) -> str:
        candidates = (
            self.workspace_root / ".venv" / "Scripts" / "python.exe",
            self.workspace_root / "venv" / "Scripts" / "python.exe",
            self.workspace_root / ".venv" / "bin" / "python",
            self.workspace_root / "venv" / "bin" / "python",
        )
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        available = shutil.which("python")
        if available and "WindowsApps" not in available:
            return available
        return sys.executable

    @staticmethod
    def _has_shell_operators(command: str) -> bool:
        quote = None
        escaped = False
        for char in command:
            if escaped:
                escaped = False
                continue
            if char == "\\" and quote == '"':
                escaped = True
                continue
            if char in ("'", '"'):
                if quote is None:
                    quote = char
                elif quote == char:
                    quote = None
                continue
            if quote is None and char in "&|;<>`":
                return True
        return False

    @staticmethod
    def _kill_process_tree(process: subprocess.Popen) -> None:
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.SubprocessError):
                process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
