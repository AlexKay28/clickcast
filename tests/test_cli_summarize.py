from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from clickcast.cli import app
from clickcast.feedback import Media, Report, StepReport, write

runner = CliRunner()


def _sidecar(tmp_path: Path, statuses: list[str], version: int = 5) -> Path:
    media = tmp_path / "tour.gif"
    report = Report(
        schema_version=version,
        clickcast_version="0.5.0",
        started_at="2026-01-01T00:00:00Z",
        duration_s=1,
        media=Media(
            path=str(media), format="gif", size_bytes=1, frame_count=1, duration_s=1, fps=1
        ),
        steps=[
            StepReport(
                index=index,
                action="fill",
                args={"value": "private-input"},
                status=status,
                duration_ms=1,
                error="private-error" if status == "failed" else None,
                error_code="timeout" if status == "failed" and version >= 3 else None,
                skip_reason="element_vanished" if status == "skipped" and version >= 3 else None,
            )
            for index, status in enumerate(statuses)
        ],
    )
    path = media.with_suffix(".gif.json")
    write(report, path)
    return path


def test_summarize_offline_success(tmp_path: Path) -> None:
    path = _sidecar(tmp_path, ["ok", "skipped"])
    result = runner.invoke(app, ["summarize", str(path), "--json"])
    assert result.exit_code == 0, result.output
    assert "private-input" not in result.stdout
    assert json.loads(result.stdout) == {
        "schema": "summarize/1",
        "sidecar": str(path),
        "sidecar_version": 5,
        "media": {"path": str(path.with_suffix("")), "duration_s": 1.0, "frames": 1},
        "steps": {"ok": 1, "failed": 0, "skipped": 1},
        "details": [{"step": 1, "status": "skipped", "skip_reason": "element_vanished"}],
        "omitted": 0,
    }


@pytest.mark.parametrize(("limit_args", "expected"), [([], 10), (["--limit", "0"], 0)])
def test_summarize_failure_and_truncation(
    tmp_path: Path, limit_args: list[str], expected: int
) -> None:
    path = _sidecar(tmp_path, ["skipped"] * 11 + ["failed"], version=1)
    result = runner.invoke(app, ["summarize", str(path), "--json", *limit_args])
    assert result.exit_code == 1
    assert result.stderr == ""
    assert "private-error" not in result.stdout
    payload = json.loads(result.stdout)
    assert payload["top_error"] == {"step": 11, "error_code": None}
    assert payload["steps"] == {"ok": 0, "failed": 1, "skipped": 11}
    assert len(payload["details"]) == expected
    assert payload["omitted"] == 12 - expected


def test_summarize_failure_code(tmp_path: Path) -> None:
    path = _sidecar(tmp_path, ["failed"])
    result = runner.invoke(app, ["summarize", str(path), "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["details"] == [
        {"step": 0, "status": "failed", "error_code": "timeout"}
    ]


@pytest.mark.parametrize("kind", ["missing", "malformed", "unsupported"])
def test_summarize_invalid_sidecar(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "tour.gif.json"
    if kind == "malformed":
        path.write_text('{"private-input":', encoding="utf-8")
    elif kind == "unsupported":
        path = _sidecar(tmp_path, [], version=999)
    result = runner.invoke(app, ["summarize", str(path), "--json"])
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert result.stderr.startswith("Error:")
    assert "private-input" not in result.stderr
