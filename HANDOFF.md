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

# T7 — Resolve server templates through the plugin-aware catalog

Implemented on branch `t7-server-template-catalog` in `/tmp/mlox-t7`, based on
T6 commit `be566bc`. Builder Leibniz completed implementation and focused checks;
independent reviewer Ptolemy found no concrete bugs and passed 35 targeted checks.
Both agent sessions are closed. The coordinator owns live verification, review,
and task-board updates. The main checkout is unchanged.

Brief: resolve exact IDs from the server-only built-in/entry-point catalog;
preserve the public `add_server(template_path=...)` signature and deliberate
path/Ubuntu shorthand compatibility in the workspace layer; remove CLI path
transformation; use plugin config objects directly even without filesystem
paths; preserve mutation commit/rollback behavior. No config-schema refactor,
remote server provisioning, service restart, merge, or deployment is included.

Verified context: `mlox/project/workspace.py:622` loads paths from the service
root; `:774` passes that loader to server registration;
`mlox/cli/specifications/server.py:19` transforms short inputs into Ubuntu paths;
`mlox/config.py:load_all_server_configs` already discovers entry-point plugins.
The public workspace signature is pinned by `tests/unit/test_project_workspace_api.py`.

Live test kit: `scripts/check_server_template_catalog.py`. It seeds a temporary
encrypted project plus a local entry-point distribution fixture and drives fresh
CLI processes. Both templates use the virtual connector backend, avoiding SSH.
Baseline run against `be566bc`: both listed IDs (`connector-server` and
`t7-isolated-connector`) fail to add. Post-change run must prove both add/reload,
legacy-path compatibility, and rejection of missing/service IDs and duplicates
without extra persisted servers. Unit tests cover Ubuntu compatibility without
contacting real hosts. Completion requires an independent review, focused
tests, a source/wheel build, and the live kit.

Coordinator verification completed:

- 379 tests passed across server template resolution, CLI/generation/error
  handling, project persistence/workspace, plugin/server/service configs, and
  application use cases. One existing Typer deprecation warning remains.
- Source distribution and wheel built using the isolated uv build environment.
- The live kit passed: both IDs discovered; built-in ID, pathless entry-point
  plugin ID, and bundled legacy path registered and reloaded; missing/service IDs
  and duplicate registration rejected with no extra persisted servers. Actual
  SQLCipher encryption was enabled. No SSH or external infrastructure was used.
- Focused flake8 error checks and `git diff --check` passed. No project typecheck
  command is configured. `origin/main` was fetched and still equals `be566bc`.

Reproduce after:

```sh
PYTHONPATH=. /home/nicococo/Projects/mlox/.venv/bin/python -m pytest tests/unit/test_server_template_resolution.py tests/unit/test_cli.py tests/unit/test_cli_generation.py tests/unit/test_cli_workspace_errors.py tests/unit/test_project* tests/unit/test_config_plugins.py tests/unit/test_server_configs.py tests/unit/test_service_configs.py tests/unit/test_application_use_cases.py -q
/home/nicococo/Projects/mlox/.venv/bin/python scripts/check_server_template_catalog.py
```

Reproduce before using a checkout of `be566bc`:

```sh
/home/nicococo/Projects/mlox/.venv/bin/python scripts/check_server_template_catalog.py --source /path/to/baseline-checkout --baseline
```

T7 is published for review at https://github.com/BusySloths/mlox/pull/122
from branch `t7-server-template-catalog` into `main`. The user authorized starting
the review process after the publication approval request. Independent review,
local checks, and live verification are complete; GitHub CI and user review may
continue on the PR. No merge/deploy grant exists. Task status stays review until
the user accepts it. The isolated worktree remains available for follow-up fixes.

Assigned Claude review: session `4176a9f5` (`t7-pr-review`) received the prompt
but could not begin because Claude reported "Login reached its time limit ·
Please run /login". The session was stopped; T7 remains assigned to Claude and
the authentication blocker is recorded in its review feedback. Sign in to Claude
again before relaunching that assigned review. This is separate from the completed
independent Codex review above.
