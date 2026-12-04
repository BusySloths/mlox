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

Merged through PR #122 into `main` as `dfe22f3` at the user's request; issue #102
is updated and closed as completed. T7 is done on the board.

Implemented on branch `t7-server-template-catalog` in `/tmp/mlox-t7`, based on
T6 commit `be566bc`. Builder Leibniz completed implementation and focused checks;
independent reviewer Ptolemy found no concrete bugs and passed 35 targeted checks.
Both agent sessions are closed. The coordinator owns live verification, review,
and task-board updates. The main checkout has been fast-forwarded to the merge.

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

PR: https://github.com/BusySloths/mlox/pull/122 (merged).
Issue: https://github.com/BusySloths/mlox/issues/102 (closed, criteria checked).

Assigned Claude review completed after retrying an initial login timeout.
Claude approved with no blocking bugs, reran all 379 tests and the encrypted
live kit, and passed both board review checks. Docs Governance and CodeQL passed
on the reviewed head. Both Claude sessions started by this coordinator are stopped.
Non-blocking findings remain recorded in T7's closed review: relative paths
currently prefer CWD over the bundled root, config.path metadata can lose its
directory, and custom filenames use the loader's existing validator selection.
No deployment was performed.

Post-merge verification on `dfe22f3`: the same 379-test suite passed again
(one existing Typer warning), and the SQLCipher-encrypted CLI kit passed all
scenarios. The temporary T7 worktree and local task branch are being removed;
the code, test kit, review evidence, and coordination lesson are preserved here
and in the PR/task record.

## Coordination lesson

Use `tsk dispatch` for assigned board tasks when delivery should include tsk's
merge/cleanup card. A manually created worktree plus `started --no-dispatch`
does not create the dispatch record linking the task to its branch/worktree.
Do not silently substitute the manual flow. Approving a review or marking a
task done alone does not merge its GitHub PR. T7 used the manual flow, so its
explicitly authorized GitHub merge and subsequent cleanup are handled directly.
