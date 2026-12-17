# Summarize a recording

Run `clickcast summarize tour.gif.json --json` to review a saved recording offline. The command reads the sidecar after the original process exits and works even when the media has been moved or deleted. Omit `--json` for text output.

JSON output uses the `summarize/1` schema and supports recording sidecar versions 1 through 5. The `steps` counts, `top_error`, `sidecar`, `sidecar_version`, and optional `media` fields follow the receipt structure. Artifact paths come from the command argument and saved media metadata. The media path retains its recorded form.

The `details` array contains up to 10 failed and skipped steps in recording order. Use `--limit N` to change this or `--limit 0` to omit the detail array entries. `omitted` counts additional failed and skipped steps. `top_error` always identifies the first failure if one occurred, even at a limit of zero. Step references are zero-based positions in the sidecar's `steps` array. Error codes and skip reasons can be `null` when unavailable. The summary excludes DOM, console messages, step inputs, and verbatim error messages.

| Exit code | Meaning |
| --- | --- |
| 0 | A valid sidecar with zero failed steps, including skip-only recordings |
| 1 | A valid sidecar containing failed steps. The summary is still written to stdout |
| 2 | An unreadable, invalid, or unsupported sidecar, or invalid CLI arguments. The diagnostic goes to stderr |
