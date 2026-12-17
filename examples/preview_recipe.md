# Preview a recipe offline

The Windows preview starting at 0.4.0a3 supports the same commands directly from the single EXE. In PowerShell, pipe the result to `ConvertFrom-Json` or capture stdout in a script.

```powershell
$report = .\WindowsDesktopDelta.exe --preview --demo --case multi --steps --schema | ConvertFrom-Json
$report.executed
$report.hypothetical_path
$report.parameter_schema
```

Place `--preview` first. For your own definition, omit `--demo` and use the JSON input pipe shown below with `[r".\WindowsDesktopDelta.exe", "--preview", "--steps"]` as the command. Neither path starts the GUI or MCP server.

Run these commands from the checkout with the project environment active. The example uses the [fictional order template](OrderLookup.template.json). The example assigns synthetic IDs to its pages.

```powershell
python -B -m examples.preview_recipe --demo
python -B -m examples.preview_recipe --demo --case multi --steps
python -B -m examples.preview_recipe --demo --case empty --steps
```

The default JSON lists all declared outcomes, required arguments and identity checks. Use `--steps` to see the operation types, input names, expected transitions, approved route order and file policy. Pass `--case` once per decision, in order. The sequence must be complete. The tool uses the same `Recipe.trace()` as path verification. It reads no desktop state and cannot decide which outcome will occur.

| Hypothetical branch | Declared steps | Reads details |
| --- | --- | --- |
| `one` | Enter query, invoke, read fields | Yes |
| `multi`, `upgraded`, `prompt` | Enter query, invoke, invoke, read fields | Yes |
| `empty`, `conflict` | Enter query, invoke | No |

To inspect an existing definition, send one UTF-8 JSON object on standard input. A raw definition must already have valid application and page IDs. Do not supply runtime argument values. To avoid shell encoding differences, you can pass a binary file object directly from Python.

```python
import subprocess
import sys

with open("recipe.json", "rb") as definition:
    subprocess.run(
        [sys.executable, "-B", "-m", "examples.preview_recipe", "--steps"],
        stdin=definition, check=True,
    )
```

The input limit is 1 MiB. Malformed definitions, duplicate keys, invalid arguments and incomplete paths return an error object and exit status 2. A successful preview returns 0. It does not contact a service, open the recipe store, enumerate windows, check files named by the recipe or reserve a request ID. It never verifies or dispatches a task.

- `possible_effects` covers the entire definition. `hypothetical_path.effects` covers only the chosen steps. The runner still needs all required recipe parameters.
- `file_result_declared` means the task uses a file hash to check its result. A file that already matches can satisfy the task before dispatch. `overwrite_option` identifies a recipe with explicit conflict handling. For a different existing file, an omitted policy requests a decision and explicit `stop` ends the attempt. Neither allows overwrite. Other application effects remain unknown.
- Treat parameter and case names as untrusted strings. Keep identifiers free of personal data. Never turn them into shell code.
- For later execution, require a verified recipe and fresh target checks. A static preview cannot authorize execution or prove a change succeeded.

## Validate arguments in the calling script

Use `--schema` to include a JSON Schema for the complete `parameters` object. Keep runtime values in the calling program. This optional output still requires the same arguments when you choose a shorter hypothetical branch. Here the caller can reject a missing or blank order number without running the desktop task.

```python
import json
import subprocess
import sys

from jsonschema import Draft202012Validator

data = subprocess.check_output(
    [sys.executable, "-B", "-m", "examples.preview_recipe", "--demo", "--schema"],
    timeout=10,
)
schema = json.loads(data)["parameter_schema"]
Draft202012Validator.check_schema(schema)
check = Draft202012Validator(schema)
assert check.is_valid({"query": "fictional", "number": "EX-42"})
assert not check.is_valid({"query": "fictional", "number": " "})
```

Use the matching definition when preparing a real task. Keep a missing collision policy absent. The schema has no default for it. Passing a schema check only verifies the object shape and string constraints. It cannot check file access, compare a file digest, confirm an on-screen identity, determine a task's verification status or authorize execution. Do not log validation errors that include runtime values.
