"""Contract checks for the CLI argument schema export."""

import json
from enum import Enum
from typing import Annotated

import pytest
import typer
from typer.main import get_command
from typer.testing import CliRunner

from clickcast.cli import _CLI_COMMAND_PARAMS, app
from clickcast.command_schema import build_command_schema


def test_nested_export_is_deterministic(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject_config_read() -> None:
        pytest.fail("Schema export loaded local configuration")

    monkeypatch.setattr("clickcast.cli._config_default_map", reject_config_read)
    runner = CliRunner()
    args = ["skill", "--schema", "feedback summary"]
    first = runner.invoke(app, args)
    second = runner.invoke(app, args)
    assert first.exit_code == second.exit_code == 0
    assert first.stdout == second.stdout
    payload = json.loads(first.stdout)
    assert payload["schema_version"] == 1
    assert payload["command"] == ["feedback", "summary"]
    assert {p["name"]: p["options"] for p in payload["parameters"]} == {
        "session": ["--session"],
        "as_json": ["--json"],
    }


@pytest.mark.parametrize("path", ["missing", "feedback missing", "shot extra", " "])
def test_unknown_command(path: str) -> None:
    result = CliRunner().invoke(app, ["skill", "--schema", path])
    assert result.exit_code == 2


def test_representative_registered_parameters() -> None:
    run = build_command_schema(app, "run", config_defaults=_CLI_COMMAND_PARAMS)
    params = {p["name"]: p for p in run["parameters"]}
    assert params["scenario_path"]["type"] == "path"
    assert params["scenario_path"]["position"] == 0
    assert params["scenario_path"]["required"]
    assert params["out"]["options"] == ["--out", "-o"]
    assert params["smooth"]["secondary_options"] == ["--no-smooth"]
    assert params["smooth"]["nargs"] == 0
    assert params["video_fps"]["range"]["min"] == 1
    assert params["video_fps"]["range"]["max"] == 120
    assert params["var"]["repeatable"]

    auto = build_command_schema(app, "auto", config_defaults=_CLI_COMMAND_PARAMS)
    params = {p["name"]: p for p in auto["parameters"]}
    assert params["fps"]["default"] == {"kind": "dynamic"}
    assert params["max_steps"]["default"] == {"kind": "static", "value": 15}
    assert params["verbose"]["count"] and params["verbose"]["repeatable"]

    install = build_command_schema(app, "install")
    engines = install["parameters"][0]
    assert engines["repeatable"] and engines["nargs"] == -1


def test_choices_and_lazy_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    fixture_app = typer.Typer()
    fixture_app.callback()(lambda: None)
    monkeypatch.setenv("SCHEMA_SECRET", "must-never-appear")

    def get_secret() -> str:
        pytest.fail("Schema construction evaluated a default factory")

    class Mode(str, Enum):
        QUICK = "quick"
        FULL = "full"

    @fixture_app.command()
    def sample(
        lazy: Annotated[str, typer.Option(default_factory=get_secret)],
        mode: Annotated[Mode, typer.Option(case_sensitive=False)] = Mode.QUICK,
        secret: Annotated[str, typer.Option(envvar="SCHEMA_SECRET")] = "",
    ) -> None:
        pytest.fail("Schema construction invoked the command")

    schema = build_command_schema(fixture_app, "sample")
    lazy_param, mode_param, secret_param = schema["parameters"]
    assert mode_param["choices"] == ["quick", "full"]
    assert mode_param["case_sensitive"] is False
    assert mode_param["default"] == {"kind": "static", "value": "quick"}
    assert secret_param["default"] == lazy_param["default"] == {"kind": "dynamic"}
    assert "must-never-appear" not in json.dumps(schema)


def test_schema_tracks_registered_parameters() -> None:
    def check(group: object, prefix: str = "") -> None:
        for name, command in getattr(group, "commands", {}).items():
            path = f"{prefix} {name}".strip()
            schema = build_command_schema(app, path)
            registered = command.params
            exported = schema["parameters"]
            assert [(p["name"], p["required"]) for p in exported] == [
                (p.name, p.required) for p in registered
            ]
            position = 0
            for spec, param in zip(exported, registered, strict=True):
                if spec["kind"] == "option":
                    assert spec["options"] == param.opts
                    assert spec["secondary_options"] == param.secondary_opts
                else:
                    assert spec["position"] == position
                    position += 1
            check(command, path)

    check(get_command(app))
