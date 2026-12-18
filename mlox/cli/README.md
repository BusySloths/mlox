# Command-Line Interface

This package exposes MLOX through Typer commands.

## Structure

- `app.py`: root command and subcommand registration.
- `context.py`: project path, password, and workspace loading.
- `commands/`: project, server, service, and model commands.
- `rendering/`: terminal output helpers.

## Workflow

Each command loads one `ProjectWorkspace`, calls its public operation, renders
the returned `OperationResult`, and exits with an appropriate status.

For automation, `mlox schema` prints a versioned JSON description of the
command tree. Use the root option before the command, for example
`mlox --output json service list`, to return a JSON object with `success`,
`code`, `message`, and `data`. Domain objects are reduced to their public
identities; credential fields are redacted. Normal output remains the default.
JSON failures have a nonzero exit code and an `error` category such as
`invalid_arguments` or `operation_failed`. Set `MLOX_PROJECT_PATH` and
`MLOX_PROJECT_PASSWORD` for non-interactive project access. The CLI loads
`.env` in the current directory without replacing existing environment values;
`--project` and `--password` override them. For example,
`mlox --output json service logs otel-0.146.1 --tail 5` uses the active project.
`mlox server logs my-bundle --tail 100` fetches logs from a log-capable server;
Ubuntu servers currently expose the system journal. The optional `--label`
selects a source for either service or server logs.
The former positional project argument is replaced by `--project`.

Workspace commands use one credential-resolution and project-opening adapter,
including model deployment and firewall access commands. Expected open failures
exit with code 1 and a concise message: `Project not found.`,
`Invalid project password or unreadable project.`, or `Could not open project.`
Wrong passwords and damaged encrypted files cannot always be distinguished.
These errors never include repository exception details, project paths, or
passwords, and do not print tracebacks. JSON mode returns the same message in
the normal failure envelope with `error: "operation_failed"` and `data: null`.
Missing project selection or a missing password in JSON mode remains an argument
error (exit 2, `invalid_arguments`). In normal mode, an omitted password prompts
with hidden input. `firewall access-hold` remains interactive and rejects JSON
mode before opening a project.

### Available templates

List all available server or service templates before adding infrastructure:

```sh
mlox server templates
mlox service templates
mlox --output json service templates
```

These commands require no project or password. Normal output is a table of
template IDs and paths, including installed plugins. Use a server template's exact
ID with `server add --server-template`, or a service template's ID with
`service add --template-id`. JSON output uses `data.configs`, with `id` and
`path` for each template. The existing `server configs list` and
`service configs list` commands remain available.

`server add --server-template` resolves exact IDs from the server catalog,
including installed `mlox.server_plugins`. For example:

```sh
mlox server add --project demo --server-template connector-server --ip connectors
```

Existing absolute and relative YAML file paths, bundled server paths such as
`connector/mlox-server.connector.yaml`, and legacy Ubuntu suffixes such as
`ubuntu.docker` remain supported. Exact catalog IDs take precedence over these
compatibility forms. Unknown IDs or missing files return code 3,
`Server template not found.` Service catalog IDs cannot select server templates.
The SDK uses the same resolution through `ProjectWorkspace.add_server(template_path=...)`.

### Temporary firewall access

The Security tab's Firewall section can grant this computer access to every
active MLOX project firewall for 15 minutes, one hour, or while the TUI remains
open. From the CLI:

```sh
mlox firewall access-add --duration 15m
mlox firewall access-add --duration 1h
mlox firewall access-hold
mlox firewall access-remove
```

Firewall policy commands follow the same edit-to-apply flow:

```sh
mlox firewall draft-add my-server 203.0.113.8/32
mlox firewall draft-remove my-server 203.0.113.8/32
mlox firewall preview my-server
mlox firewall apply my-server
mlox firewall persist my-server
```

Draft edits stay local until `apply`; `persist` saves the applied policy for
reboots.

`hold` renews a five-minute server-side lease every two minutes; Ctrl-C removes
the CLI lease, and a crash or lost connection lets it expire. The TUI hold also
stops renewing when the TUI closes. Add/remove reports the result for each
server; inactive firewalls are skipped, and unreachable servers may need a
retry. A per-user identifier in `$XDG_STATE_HOME/mlox` (or
`~/.local/state/mlox`) identifies this computer's grant separately from other
computers. Removing one grant does not remove another grant for the same IP or
change permanently trusted sources.

Ubuntu hosts need the `ipset` package for temporary access; MLOX installs it
during server setup. On an existing server without it, install the Ubuntu
`ipset` package before adding temporary access. The address is what
each server observes as the SSH client: computers behind the same NAT share
access, and an SSH jump host may be the observed address. With a browser-hosted
TUI, “this computer” is the machine running MLOX, not the browser. A grant trusts that
source for all ports and protocols controlled by the firewall. It does not
change service authentication, and expiration does not terminate connections
that the existing-connection rule already permits. Temporary grants are kept in
runtime state and are not saved by “Persist rules for reboots”.

`mlox project push --ip my-server` and `mlox project pull --ip my-server`
transfer encrypted project snapshots through a registered server. Add `--name project-name` to
select a project; see the [project-file guide](../../docs/PROJECT_FILES.md#copy-projects-between-computers)
for registry, SSH, replacement, and collision behavior.

Use `project inspect`, `server inspect <UUID-or-server-identifier>`, or
`service inspect <UUID-or-name>` to examine individual resources. Service and
server lists include UUIDs and capabilities; services also include their server
UUID and configured binding UUIDs. Names must be unambiguous for inspection.
Server inspection includes `ssh_username`, the account mlox uses to connect;
it is null for servers without SSH access.

For server-targeting commands such as `server exec` and `service add`, you can
use a bundle name or a unique suffix of its server address in place of the full
IP or hostname. For example, `--ip 42` selects `192.0.2.42` if no other server
address ends in `42`. Exact addresses take precedence; ambiguous names or
suffixes are rejected. Register a new server using its full address.

Run a non-interactive command on a managed SSH server through the workspace:

```sh
mlox --output json server exec --ip 192.0.2.10 --command 'docker ps'
mlox server exec --ip 192.0.2.10 --command 'systemctl status docker' --sudo --timeout 30
```

The result data contains `stdout`, `stderr`, `exit_code`, and `timed_out`.
Nonzero remote exit codes are returned as CLI exit codes; a timeout returns 124
with any captured output. The default command timeout is 60 seconds. A timeout
closes the SSH connection but cannot guarantee that remote processes stop.
Commands run through the server shell without a PTY or interactive input.
The managed SSH and sudo credentials are used without printing them; command
output itself is returned as-is. Remote commands can change server state and
do not change or automatically refresh the saved project state.

The CLI currently covers project creation, server and service lifecycle basics,
template lists, model listing and deployment. Useful workspace operations still
missing from the CLI include service/server health, service start/stop/restart,
telemetry and secret-manager binding changes, and the Operations and knowledge APIs.

## System Role

The CLI is an adapter. Keep business logic in `mlox.application` and
`mlox.project`; commands should focus on arguments, validation, and output.


## Granting SSH access

Add a client's public key to the existing managed mlox account:

```sh
mlox server add-ssh-key --ip 192.0.2.10 --public-key "$(cat client.pub)"
```

The response identifies the login username. The client can then connect using
`ssh -i ~/.ssh/id_ed25519 USERNAME@192.0.2.10` (add `-p PORT` for a custom SSH
port). They keep their private key locally; no server password is required.
This grants the same account and file access as mlox, rather than creating a
separate Linux user. Password and root login settings are unchanged.

Revoke that key with:

```sh
mlox server remove-ssh-key --ip 192.0.2.10 --public-key "$(cat client.pub)"
```

Both commands are idempotent and compare key material independently of comments.
Removal also matches entries with authorized_keys options and refuses to remove
mlox's managed access key. Revocation prevents new logins; existing SSH sessions
remain connected. These operations use the managed SSH connection and Python 3
on the server and take effect without restarting SSH. They update the remote
account, not the saved project state. The corresponding workspace methods are
`add_server_ssh_key(ip=..., public_key=...)` and
`remove_server_ssh_key(ip=..., public_key=...)`.

### Server updates

Use `mlox server update-check SERVER` to refresh metadata and list system and
backend package candidates. `mlox server update SERVER` applies system updates;
`--scope backend` selects Docker packages, and `--scope all` includes both.
Scope support follows `system_updatable` and `backend_updatable`; K3s and Native
accept only system updates. Repeat `--package NAME` to select individual packages. Holds are respected,
compatibility fixes run automatically, and reboot requirements are reported.
See [server updates](../../docs/SERVER_UPDATES.md) for supported targets,
transaction behavior, and the distinction between updates and future upgrades.

Template selectors also accept case-insensitive substrings of the catalog ID.
All terms must match; quote multiple terms in add options:

```bash
mlox server templates ubuntu docker
mlox service configs list postgres docker
mlox server add --project demo --server-template "connector server" --ip connectors
mlox service add --project demo --server-ip connectors --template-id "postgres docker"
```

Exact IDs take precedence. Server paths and legacy Ubuntu suffixes also retain
precedence. A unique substring match selects that template; multiple matches fail
and list all matching IDs so you can narrow the selector. No matches fail as
not found. Listing commands accept zero or more terms and list everything when
no terms are supplied. Matching uses IDs only, never template paths.
