import difflib
import os
import tempfile
from pathlib import Path
from typing import List, Optional
from kodra.security.policy import SecurityPolicy

MAX_TEXT_FILE_BYTES = 5 * 1024 * 1024


class FileSystemEngine:
    def __init__(self, workspace_root: Path, policy: Optional[SecurityPolicy] = None):
        self.workspace_root = workspace_root.resolve()
        self.policy = policy or SecurityPolicy(self.workspace_root)

    def resolve_safe(self, rel_path: str) -> Path:
        return self.policy.sanitize_path(rel_path)

    def create_directory(self, rel_path: str) -> Path:
        target = self.resolve_safe(rel_path)
        target.mkdir(parents=True, exist_ok=True)
        return target

    def create_file(self, rel_path: str, content: str = "") -> Path:
        if len(content.encode("utf-8")) > MAX_TEXT_FILE_BYTES:
            raise ValueError(f"File exceeds the {MAX_TEXT_FILE_BYTES}-byte size limit")
        target = self.resolve_safe(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8", newline="") as file:
            file.write(content)
        return target

    def modify_file(self, rel_path: str, content: str) -> Path:
        if len(content.encode("utf-8")) > MAX_TEXT_FILE_BYTES:
            raise ValueError(f"File exceeds the {MAX_TEXT_FILE_BYTES}-byte size limit")
        target = self.resolve_safe(rel_path)
        if target.exists() and target.stat().st_size > MAX_TEXT_FILE_BYTES:
            raise ValueError(f"Refusing to modify file larger than {MAX_TEXT_FILE_BYTES} bytes")
        target.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_write(target, self._match_newlines(target, content))
        return target

    def replace_text(self, rel_path: str, search_text: str, replacement_text: str) -> Path:
        """Replace one exact source fragment, refusing ambiguous or stale edits."""
        if not search_text:
            raise ValueError("search_text must not be empty")
        target = self.resolve_safe(rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {rel_path}")
        if target.stat().st_size > MAX_TEXT_FILE_BYTES:
            raise ValueError(f"Refusing to modify file larger than {MAX_TEXT_FILE_BYTES} bytes")
        original = target.read_bytes().decode("utf-8")
        newline = "\r\n" if "\r\n" in original else "\n"
        normalized = original.replace("\r\n", "\n")
        search_text = search_text.replace("\r\n", "\n")
        replacement_text = replacement_text.replace("\r\n", "\n")
        matches = normalized.count(search_text)
        if matches != 1:
            raise ValueError(f"Expected exactly one match in {rel_path}, found {matches}; no changes made")
        updated = normalized.replace(search_text, replacement_text, 1)
        if newline == "\r\n":
            updated = updated.replace("\n", "\r\n")
        if len(updated.encode("utf-8")) > MAX_TEXT_FILE_BYTES:
            raise ValueError(f"Updated file exceeds the {MAX_TEXT_FILE_BYTES}-byte size limit")
        self._atomic_write(target, updated)
        return target

    def delete_file(self, rel_path: str) -> bool:
        target = self.resolve_safe(rel_path)
        if target.exists() and target.is_file():
            target.unlink()
            return True
        elif target.exists() and target.is_dir():
            # Only remove directory if empty for safety
            target.rmdir()
            return True
        return False

    def read_file(self, rel_path: str) -> str:
        target = self.resolve_safe(rel_path)
        if not target.exists():
            raise FileNotFoundError(f"File not found: {rel_path}")
        if target.stat().st_size > MAX_TEXT_FILE_BYTES:
            raise ValueError(f"File exceeds the {MAX_TEXT_FILE_BYTES}-byte read limit")
        return target.read_bytes().decode("utf-8").replace("\r\n", "\n")

    @staticmethod
    def _match_newlines(target: Path, content: str) -> str:
        if not target.is_file():
            return content
        try:
            existing = target.read_bytes()[:MAX_TEXT_FILE_BYTES].decode("utf-8")
        except (OSError, UnicodeError):
            return content
        if "\r\n" in existing:
            return content.replace("\r\n", "\n").replace("\n", "\r\n")
        return content

    @staticmethod
    def _atomic_write(target: Path, content: str) -> None:
        fd, temporary_name = tempfile.mkstemp(prefix=".kodra-", suffix=".tmp", dir=target.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
                stream.write(content)
            if target.exists():
                try:
                    os.chmod(temporary, target.stat().st_mode)
                except OSError:
                    pass
            os.replace(temporary, target)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def file_exists(self, rel_path: str) -> bool:
        try:
            target = self.resolve_safe(rel_path)
            return target.exists()
        except Exception:
            return False

    def get_diff(self, rel_path: str, new_content: str) -> str:
        old_content = ""
        if self.file_exists(rel_path):
            old_content = self.read_file(rel_path)
        diff = difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
        return "".join(diff)

    def list_files(self, limit: int = 500) -> List[str]:
        results: List[str] = []
        ignored_names = {
            "node_modules",
            ".git",
            ".venv",
            "venv",
            "dist",
            "build",
            "__pycache__",
            ".pytest_cache",
            ".pytest-tmp",
            ".next",
            ".dart_tool",
            "coverage",
            "target",
            "vendor",
            ".idea",
            ".aws",
            ".ssh",
        }

        for current, dirs, filenames in os.walk(self.workspace_root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in ignored_names)
            for filename in sorted(filenames):
                if filename.lower() in {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519"} or filename.lower().startswith(".env."):
                    continue
                path = Path(current) / filename
                try:
                    rel = path.relative_to(self.workspace_root).as_posix()
                    if path.is_symlink():
                        continue
                    results.append(rel)
                except (OSError, ValueError):
                    continue
        return sorted(results)[:max(0, limit)]
