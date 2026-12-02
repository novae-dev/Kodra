from pathlib import Path

import pytest

from kodra.cli import inspect_project, main
from kodra.providers.parser import parse_plan_json


def test_cli_help_and_version(capsys):
    with pytest.raises(SystemExit) as help_exit:
        main(["--help"])
    assert help_exit.value.code == 0
    assert "--workspace" in capsys.readouterr().out
    with pytest.raises(SystemExit) as version_exit:
        main(["--version"])
    assert version_exit.value.code == 0


def test_inspector_reports_stack_and_manifests(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'", encoding="utf-8")
    (tmp_path / "secret.env").write_text("TOKEN=must-not-be-read", encoding="utf-8")
    from kodra.engine.filesystem import FileSystemEngine
    context = inspect_project(tmp_path, FileSystemEngine(tmp_path))
    assert "Python" in context["tech_stack"]
    assert "pyproject.toml" in context["dependency_files"]
    assert "secret.env" not in context["dependency_files"]


@pytest.mark.parametrize("response", ["not json", '{"steps":[]}', '{"steps":[{"operation":"unknown"}]}'])
def test_bad_model_plans_are_rejected(response):
    with pytest.raises(ValueError, match="Invalid plan response"):
        parse_plan_json(response, "task")

