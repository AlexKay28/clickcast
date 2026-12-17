# Structured CLI errors

Put `--json-errors` first, before the command. On failure the CLI writes one
JSON object to stderr and preserves the command's exit status. Stdout keeps
the usual command output, including any JSON, validation diagnostics, or
completion events. On success stderr is quiet. Without the flag the CLI uses
its normal diagnostics and interactive browser setup.

```sh
clickcast --json-errors run tour.yml --emit-events 2>error.json
```

For example, a missing browser produces this record.

```json
{
  "schema_version": 1,
  "error_code": "browser_unavailable",
  "message": "Browser unavailable.",
  "retryable": true,
  "suggested_action": "Run clickcast doctor --json and install the required engine.",
  "exit_code": 1
}
```

Branch on `error_code`. Messages and suggestions are for display. The CLI
omits raw exceptions and argument values from the error object. The flag
does not sanitize normal stdout, recordings or files.

| Code | Recovery |
| --- | --- |
| `invalid_arguments` | Read the command schema or help and correct the invocation. |
| `invalid_scenario` | Run `clickcast validate tour.yml --json` and fix the reported field. |
| `invalid_sidecar` | Check the recording path and format. |
| `browser_unavailable` | Check `clickcast doctor --json`. Install the missing or outdated engine, then retry. |
| `recording_failed` | Review the failed steps in the summary on stdout. |
| `timeout`, `locator_missing`, `selector_ambiguous`, `cross_origin`, `navigation_error`, `other` | Check page state and the failing step before taking further action. |
| `runtime_error` | Inspect artifacts and application state before deciding whether to repeat the operation. |

Only a browser preflight failure sets `retryable` to true. The agent can
repeat the command after setup because no browser action ran. A timed-out
click may already have submitted a form. For that case inspect the receipt
or page first. This mode never prompts for installation or retries the tour.
