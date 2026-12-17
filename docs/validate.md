# Validate a scenario offline

```sh
clickcast validate tour.yml
clickcast validate tour.yml --json --var base_url=https://example.com
```

Validation uses the same loader as `clickcast run`. It checks YAML syntax, the
scenario structure, action names, supported step shapes, modeled field types
and constraints, and references to scenario variables. Quote placeholders
inside string fields as in `goto: "{{ base_url }}/tour"`. Each `--var key=value`
overrides the matching default under the YAML `variables` mapping. The loader
substitutes variables in string fields after parsing the typed scenario.

The command exits with status 0 for a valid scenario and 1 for a validation
failure. The default output is human-readable. With `--json`, standard output
contains one object with a Boolean `valid` and a `diagnostics` array. The array
is empty on success and contains the first failure otherwise.

```json
{
  "valid": false,
  "diagnostics": [
    {
      "code": "missing_variable",
      "message": "undefined scenario variable 'base_url' — pass '--var base_url=<value>' on the CLI or declare it under 'variables:' in the scenario YAML",
      "path": ["steps", 0, "url"]
    }
  ]
}
```

Use `code` to identify the failure category. The `path` uses typed field names
and zero-based list indices. YAML syntax errors may include one-based `line`
and `column` numbers. Diagnostics omit input values.

Validation does not start or install a browser, contact a target, execute
steps, or create recordings. A live run is required to check whether a URL
is reachable, selectors match the intended elements, waits resolve,
JavaScript executes successfully, or capture and rendering produce the
expected output.
