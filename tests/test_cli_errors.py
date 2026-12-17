import json
from unittest.mock import patch

import pytest
import typer
from typer.testing import CliRunner

from clickcast.cli import app
from clickcast.cli_errors import classify_failure
from clickcast.core.engines import EngineNotInstalledError

runner = CliRunner()


@pytest.mark.parametrize(
    ("args", "code", "status"),
    [
        (["--SECRET"], "invalid_arguments", 2),
        (["run", "SECRET.yml"], "invalid_scenario", 1),
        (["auto", "https://example.com", "--pace", "SECRET"], "invalid_arguments", 1),
        (["summarize", "SECRET.json"], "invalid_sidecar", 2),
    ],
)
def test_safe_errors(args, code, status):
    result = runner.invoke(app, ["--json-errors", *args])
    assert result.exit_code == status
    assert result.stdout == ""
    assert "SECRET" not in result.stderr
    error = json.loads(result.stderr)
    assert error["schema_version"] == 1
    assert error["exit_code"] == status
    assert error["error_code"] == code
    assert error["retryable"] is False
    assert error["message"] and error["suggested_action"]


@pytest.mark.parametrize(
    ("exception", "code", "retryable"),
    [
        (EngineNotInstalledError("chromium"), "browser_unavailable", True),
        (RuntimeError("SECRET"), "runtime_error", False),
    ],
)
def test_browser_errors_never_prompt_or_retry(exception, code, retryable):
    with (
        patch("clickcast.cli._do_shot", side_effect=exception) as shot,
        patch("clickcast.cli.typer.confirm") as prompt,
    ):
        result = runner.invoke(app, ["--json-errors", "shot", "https://example.com/?key=SECRET"])
    assert result.exit_code == 1
    assert "SECRET" not in result.output
    assert json.loads(result.stderr)["error_code"] == code
    assert json.loads(result.stderr)["retryable"] is retryable
    prompt.assert_not_called()
    shot.assert_awaited_once()


@pytest.mark.parametrize("code", ["timeout", "other"])
def test_async_failure_keeps_event_stream(code):
    async def fail(**kwargs):
        typer.echo('{"event":"tour_complete"}')
        typer.echo("SECRET", err=True)
        classify_failure(code)
        raise typer.Exit(1)

    with patch("clickcast.cli._do_auto", fail):
        result = runner.invoke(app, ["--json-errors", "auto", "https://example.com"])
    assert json.loads(result.stdout)["event"] == "tour_complete"
    assert json.loads(result.stderr)["error_code"] == code
    assert "SECRET" not in result.output


def test_success_and_default_mode_are_unchanged():
    result = runner.invoke(app, ["--json-errors", "skill", "--json"])
    assert result.exit_code == 0
    assert result.stderr == ""
    assert json.loads(result.stdout)["commands"]
    default = runner.invoke(app, ["run", "missing.yml"])
    assert default.exit_code == 1
    assert "scenario:" in default.output
