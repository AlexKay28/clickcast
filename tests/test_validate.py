"""Offline scenario validation through the CLI."""

import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from clickcast.cli import app
from clickcast.core.actions import GotoStep
from clickcast.scenario import load
from clickcast.scenario import scenario as scenario_module

runner = CliRunner()


@pytest.fixture(autouse=True)
def forbid_browser(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    session = Mock(side_effect=AssertionError("validation started a browser session"))
    execute = Mock(side_effect=AssertionError("validation executed a scenario step"))
    monkeypatch.setattr(scenario_module, "Session", session)
    monkeypatch.setattr(scenario_module, "execute", execute)
    yield
    session.assert_not_called()
    execute.assert_not_called()


def test_validate_accepts_valid_scenario(tmp_path: Path) -> None:
    path = tmp_path / "tour.yaml"
    path.write_text("steps:\n  - goto: https://example.invalid\n  - screenshot: result.png\n")

    human = runner.invoke(app, ["validate", str(path)])
    machine = runner.invoke(app, ["validate", str(path), "--json"])

    assert human.exit_code == machine.exit_code == 0
    assert "valid" in human.output
    assert json.loads(machine.output) == {"valid": True, "diagnostics": []}
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    ("text", "code", "path_parts"),
    [
        ("steps: false", "invalid_field", ["steps"]),
        ("meta: []", "invalid_field", ["meta"]),
        ("steps: [SECRET", "invalid_yaml", []),
        ("steps:\n  - SECRET: yes", "unknown_action", ["steps", 0]),
        ("steps:\n  - click: '#go'\n    repeat: SECRET", "invalid_field", ["steps", 0, "repeat"]),
        ('steps:\n  - goto: "{{ url }}"', "missing_variable", ["steps", 0, "url"]),
    ],
)
def test_validate_reports_safe_diagnostics(
    tmp_path: Path, text: str, code: str, path_parts: list[str | int]
) -> None:
    path = tmp_path / "tour.yaml"
    path.write_text(text)

    for flags in ([], ["--json"]):
        result = runner.invoke(app, ["validate", str(path), *flags])
        assert result.exit_code == 1
        assert code in result.output
        assert "SECRET" not in result.output
        if flags:
            payload = json.loads(result.output)
            assert payload["valid"] is False
            (diagnostic,) = payload["diagnostics"]
            assert diagnostic["code"] == code
            assert diagnostic["path"] == path_parts
            if code == "invalid_yaml":
                assert diagnostic["line"] == 1
                assert diagnostic["column"] > 1


def test_validate_substitutes_cli_and_yaml_variables(tmp_path: Path) -> None:
    path = tmp_path / "tour.yaml"
    path.write_text('variables:\n  page: tour\nsteps:\n  - goto: "{{ url }}/{{ page }}"')
    result = runner.invoke(
        app, ["validate", str(path), "--json", "--var", "url=https://example.invalid/SECRET"]
    )
    assert result.exit_code == 0
    assert "SECRET" not in result.output
    step = load(path, variables={"url": "https://example.invalid"}).steps[0]
    assert isinstance(step, GotoStep)
    assert step.url == "https://example.invalid/tour"


def test_validate_does_not_echo_malformed_cli_variable(tmp_path: Path) -> None:
    path = tmp_path / "tour.yaml"
    path.write_text("steps: []")
    result = runner.invoke(app, ["validate", str(path), "--json", "--var", "SECRET"])
    assert result.exit_code == 1
    assert "SECRET" not in result.output
    assert json.loads(result.output)["diagnostics"][0]["code"] == "invalid_variable"
