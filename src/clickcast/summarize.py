"""Summarize a saved recording without accessing its media."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError

from clickcast.cli_errors import classify_failure
from clickcast.feedback import Report, load

DEFAULT_LIMIT = 10
SUPPORTED_VERSIONS = (1, 2, 3, 4, 5)


def _build_summary(report: Report, path: Path, limit: int) -> dict[str, Any]:
    counts = {"ok": 0, "failed": 0, "skipped": 0}
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "schema": "summarize/1",
        "sidecar": str(path),
        "sidecar_version": report.schema_version,
        "steps": counts,
        "details": details,
    }
    if report.media.path:
        if not math.isfinite(report.media.duration_s):
            raise ValueError("Invalid media duration.")
        summary["media"] = {
            "path": report.media.path,
            "duration_s": round(report.media.duration_s, 1),
            "frames": report.media.frame_count,
        }

    for position, step in enumerate(report.steps):
        if step.status not in counts:
            raise ValueError(f"Unknown status at step {position}.")
        counts[step.status] += 1
        if step.status == "ok":
            continue

        detail: dict[str, Any] = {"step": position, "status": step.status}
        if step.status == "failed":
            summary.setdefault("top_error", {"step": position, "error_code": step.error_code})
            detail["error_code"] = step.error_code
        else:
            detail["skip_reason"] = step.skip_reason
        if len(details) < limit:
            details.append(detail)

    summary["omitted"] = counts["failed"] + counts["skipped"] - len(details)
    return summary


def summarize(
    sidecar_path: Annotated[Path, typer.Argument(help="Path to a saved recording sidecar.")],
    json_output: Annotated[
        bool, typer.Option("--json", help="Output machine-readable JSON.")
    ] = False,
    limit: Annotated[
        int, typer.Option(min=0, help="Maximum number of failed or skipped step details.")
    ] = DEFAULT_LIMIT,
) -> None:
    """Summarize a saved recording offline."""
    try:
        report = load(sidecar_path)
        if report.schema_version not in SUPPORTED_VERSIONS:
            raise ValueError(f"Unsupported sidecar version {report.schema_version}.")
        summary = _build_summary(report, sidecar_path, limit)
    except (OSError, UnicodeError, ValidationError):
        typer.echo("Error: could not read a valid recording sidecar.", err=True)
        classify_failure("invalid_sidecar")
        raise typer.Exit(2) from None
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        classify_failure("invalid_sidecar")
        raise typer.Exit(2) from None

    counts = summary["steps"]
    if json_output:
        typer.echo(json.dumps(summary, separators=(",", ":")))
    else:
        typer.echo(f"{counts['ok']} ok, {counts['failed']} failed, {counts['skipped']} skipped")
        if "top_error" in summary:
            first = summary["top_error"]
            typer.echo(
                f"First failure at step {first['step']} ({first['error_code'] or 'unknown'})"
            )
        for item in summary["details"]:
            cause = item.get("error_code") or item.get("skip_reason") or "unknown"
            typer.echo(f"Step {item['step']} {item['status']} ({cause})")
        if summary["omitted"]:
            typer.echo(f"{summary['omitted']} additional step details omitted")
        typer.echo(f"Sidecar: {summary['sidecar']}")
        if "media" in summary:
            typer.echo(f"Media: {summary['media']['path']}")
    if counts["failed"]:
        classify_failure("recording_failed")
        raise typer.Exit(1)
