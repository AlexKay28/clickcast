"""Opt-in, single-record stderr contract at the outer Typer boundary."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from contextlib import redirect_stderr
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from typer.core import TyperGroup


# None outside --json-errors. Never propagate free-form exception text, URLs,
# parameter values or selectors into the error record.
@dataclass
class _Failure:
    # asyncio.run copies the context. Keep the same per-invocation record
    # so a failed step can report its code back to the synchronous CLI.
    code: str = "runtime_error"


_failure: ContextVar[_Failure | None] = ContextVar("cli_failure", default=None)
_GUIDANCE = {
    "invalid_arguments": ("Invalid command or arguments.", "Check the command's --help output."),
    "invalid_scenario": ("Invalid scenario.", "Run clickcast validate on the file with --json."),
    "browser_unavailable": (
        "Browser unavailable.",
        "Run clickcast doctor --json and install the required engine.",
    ),
    "invalid_sidecar": ("Cannot read recording.", "Check the sidecar path and schema version."),
    "recording_failed": (
        "Recording contains failed steps.",
        "Inspect the summary before replaying.",
    ),
    "other": ("Browser action failed.", "Inspect the recorded step before retrying."),
    "runtime_error": ("Command failed.", "Inspect the current state before repeating any actions."),
    "timeout": ("Action timed out.", "Check whether the action took effect before retrying."),
    "locator_missing": ("Target not found.", "Inspect the page and update the selector."),
    "selector_ambiguous": ("Multiple targets matched.", "Use a more specific selector."),
    "navigation_error": ("Navigation failed.", "Check the destination and current page state."),
    "cross_origin": ("Cross-origin action blocked.", "Check the target origin."),
}


def json_errors_enabled() -> bool:
    return _failure.get() is not None


def classify_failure(code: str | None) -> None:
    record = _failure.get()
    if record is not None and code is not None and code in _GUIDANCE:
        record.code = code


def _emit(exit_code: int) -> None:
    record = _failure.get()
    code = record.code if record else "runtime_error"
    if code == "runtime_error" and exit_code == 2:
        code = "invalid_arguments"
    message, action = _GUIDANCE[code]
    print(
        json.dumps(
            {
                "schema_version": 1,
                "error_code": code,
                "message": message,
                "retryable": code == "browser_unavailable",
                "suggested_action": action,
                "exit_code": exit_code,
            }
        ),
        file=sys.stderr,
    )


class ErrorGroup(TyperGroup):
    """Catch usage errors before callbacks run, preserving Typer's exit codes."""

    def main(self, args: Sequence[str] | None = None, *a: Any, **kw: Any) -> Any:
        argv = sys.argv[1:] if args is None else args
        if not argv or argv[0] != "--json-errors":
            return super().main(args, *a, **kw)
        token = _failure.set(_Failure())
        try:
            try:
                # Suppress Rich diagnostics and progress without buffering secrets.
                with open(os.devnull, "w") as sink, redirect_stderr(sink):
                    return super().main(args, *a, **kw)
            except SystemExit as exc:
                if exc.code:
                    _emit(exc.code if isinstance(exc.code, int) else 1)
                raise
            except Exception:
                _emit(1)
                raise SystemExit(1) from None
        finally:
            _failure.reset(token)
