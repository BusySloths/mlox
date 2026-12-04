# T6 — Normalize CLI workspace-open errors

Implemented; T6 remains in review, assigned to Claude. T7 is next in sequence.

- `mlox.cli.context.open_workspace` resolves credentials and maps expected
  project-open failures to fixed messages and exit 1 using the existing output
  envelope. Domain and persistence exception classes remain independent of Typer.
- Generated workspace commands, model deployment, and firewall access-hold use
  the adapter. Credential argument errors remain exit 2. A missing model
  `--name` now produces an argument error instead of an AttributeError.
- The CLI README documents the error contract. Regression coverage lives in
  `tests/unit/test_cli_workspace_errors.py` (111 cases).
- Independent review of the production changes and the model argument follow-up
  found no concrete bugs. Review agents are closed.
- Live subprocess checks with actual SQLCipher encryption passed 30 failure
  scenarios (missing, wrong-password, corrupt; explicit/environment credentials;
  generated server, model deployment, and interactive firewall paths), one
  successful workspace open, and missing model `--name` validation. No real
  infrastructure was contacted.
- Source distribution and wheel built successfully with `uv build` using an
  isolated cache. Focused flake8 checks for Python errors and `git diff --check`
  passed. No project typecheck command is configured.
- The focused CLI and project suite passed: 232 tests, with one existing Typer
  deprecation warning.

Reproduce the focused test suite:

```sh
.venv/bin/python -m pytest tests/unit/test_cli_workspace_errors.py tests/unit/test_cli.py tests/unit/test_cli_generation.py tests/unit/test_project* -q
```

The user requested committing and pushing these changes to the current branch
(`main`). No pull request or deployment is part of this delivery. The assigned
Claude reviewer launch was blocked by automatic approval review because sending
source to that service needs explicit approval; that review remains pending.
