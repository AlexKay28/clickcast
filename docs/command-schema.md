# CLI command schema v1

Run `clickcast skill --schema 'feedback summary'` to print the JSON metadata
for one installed command. Quote nested command paths as a single argument.
The export works offline and reads the registered Typer definitions. The
existing [skill brief JSON](skill-schema/v1.json) remains available through
`clickcast skill --json`.

The envelope contains `schema_version` (currently `1`), `command` (an array
of path segments), `help`, and `parameters` in registration order. Each
parameter includes its internal `name`, `kind` (`argument` or `option`),
`type`, `required`, `repeatable`, `nargs`, and `default`. The `help` field
appears when the CLI supplies a parameter description.

- Arguments use zero-based `position`. Options include all spellings under
  `options` and any negative spellings under `secondary_options`.
- `nargs` counts tokens per occurrence. Use `0` for switches and counting
  options, and `-1` for a variadic argument. Options expose `flag` and `count`
  separately.
- A `choice` includes the CLI token strings in `choices` and
  `case_sensitive`. Numeric `range` records available `min` and `max`
  bounds and indicates open endpoints or clamping. Tuple types list their
  component types in `items`. File and path types can include
  `path_constraints` from the parser.
- `default.kind` is `static` for a safe declared value (included as
  `value`), `dynamic` for a configurable, environment-backed, or callable
  default, `none` when the parser supplies no value, or `omitted` when a
  default cannot safely be exported. Command handlers can perform
  additional validation or choose further fallbacks at runtime. For
  example, `feedback summary` resolves the session when omitted.

## Generate a tool definition

This example converts the text and boolean options of `feedback summary`
to a JSON Schema object that can be used as a tool's input definition.

```sh
clickcast skill --schema 'feedback summary' |
  jq '{
    name: (.command | join("_")),
    description: .help,
    parameters: {
      type: "object",
      properties: (.parameters | map({
        key: .name,
        value: {
          type: (if .type == "text" then "string" else .type end),
          description: .help
        }
      }) | from_entries),
      required: [.parameters[] | select(.required) | .name],
      additionalProperties: false
    }
  }'
```

For input `{"session":"demo","as_json":true}`, combine the command path with
the registered option spellings. Pass the session as the value following
`--session` and emit the switch `--json` without a value.

```sh
clickcast feedback summary --session demo --json
```

When invoking from code, pass each token as a separate argv element. Omit
unspecified options so the CLI can apply its defaults. For positional
arguments, append values in `position` order.
