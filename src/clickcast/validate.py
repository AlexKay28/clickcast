"""Offline scenario validation command."""

import json
from pathlib import Path
from typing import Annotated

import typer

from clickcast.cli_errors import classify_failure
from clickcast.scenario import ScenarioError, load


def parse_variables(pairs: list[str] | None) -> dict[str, str]:
    variables: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise typer.BadParameter("--var must be key=value")
        key, value = pair.split("=", 1)
        variables[key] = value
    return variables


def validate(
    scenario_path: Annotated[Path, typer.Argument(help="Path to a scenario file.")],
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON diagnostics.")] = False,
    var: Annotated[
        list[str] | None,
        typer.Option("--var", help="Inject a scenario variable as key=value."),
    ] = None,
) -> None:
    """Check a YAML scenario offline."""
    error = None
    try:
        load(scenario_path, variables=parse_variables(var))
    except typer.BadParameter as exc:
        error = ScenarioError(str(exc), code="invalid_variable")
    except ScenarioError as exc:
        error = exc

    if json_output:
        diagnostics = []
        if error is not None:
            diagnostic: dict[str, object] = {
                "code": error.code,
                "message": str(error),
                "path": list(error.path),
            }
            if error.line is not None:
                diagnostic.update(line=error.line, column=error.column)
            diagnostics.append(diagnostic)
        typer.echo(json.dumps({"valid": error is None, "diagnostics": diagnostics}))
    elif error is not None:
        location = ".".join(map(str, error.path))
        if error.line is not None:
            location = f"line {error.line}, column {error.column}"
        prefix = f"{location}: " if location else ""
        typer.echo(f"{prefix}{error} [{error.code}]", err=True)
    else:
        typer.echo("Scenario is valid.")

    if error is not None:
        classify_failure("invalid_scenario")
        raise typer.Exit(1)
