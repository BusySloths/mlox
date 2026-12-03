# Server package updates

Package maintenance uses two independent capabilities:

| Target | `system_updatable` | `backend_updatable` |
| --- | --- | --- |
| Ubuntu Native | Yes | No separate runtime |
| Ubuntu Docker | Yes | Yes |
| Ubuntu K3s | Yes | No |
| Ubuntu Simple, local, connector | No | No |

Multipass variants follow their corresponding Ubuntu target. System support is
advertised in the template's server capabilities, and backend support in its
backend capabilities. The generic `updatable` capability has been replaced.

## Check and apply

```sh
mlox server update-check my-server
mlox server update my-server                       # system packages
mlox server update my-server --scope backend       # Docker runtime packages
mlox server update my-server --scope all
mlox server update my-server --package openssl
mlox server update my-server --scope backend --package docker-ce --package docker-ce-cli
mlox --output json server update-check my-server
```

Server identifiers accept the same addresses, bundle names, and unique address
suffixes as other server commands. Use `--project` and `--password`, or the
usual environment variables, to select a project.

The TUI exposes this workflow under **Security → Updates**. Choose a server,
check for updates, select a scope, optionally enter space-separated package
names, then apply. Only supported scopes are offered; K3s and Native offer System,
while Docker also offers Backend and Both. Checks refresh APT metadata but do not install packages or
run compatibility fixes. The table shows installed and candidate versions,
system/backend classification, and holds. Each apply performs a fresh check.

System packages exclude Docker Engine, Docker CLI, containerd, runc, Buildx,
and Compose packages on Docker targets. Native targets have no separate
runtime packages. Backend here means the server runtime, not service images,
Helm charts, Python application dependencies, or the mlox client itself.

K3s installs its runtime and bundled containerd outside APT. Its backend status
is explicitly **unsupported**, not “up to date”; backend and combined apply
requests fail before changing packages. K3s runtime maintenance needs a future
cluster-aware workflow, preserving node configuration and ordering controller
and agent updates. The current capability still checks and updates its APT
system packages.

## Transaction behavior

Updates use the candidate versions selected by configured APT repositories and
pin those versions for the transaction. Existing package holds remain in place.
Selecting a held package explicitly is an error; bulk updates skip held packages.
An APT simulation runs before installation. Package removal is refused, and a
simulation that crosses system/backend scopes requires `--scope all`. New
package dependencies within a scope may be installed. An explicit package list
selects the requested targets; APT can also update their dependencies.

APT metadata refresh fails if a repository cannot be refreshed. Remote command
failures stop the operation. Failed transactions or fixes may leave partial
changes; check again before retrying. Updates can restart services. A reboot
requirement is reported, but this workflow never reboots automatically. Update
checks and reports are live results, not persisted project inventory.

## Compatibility fixes

`AbstractSystemUpdatableServer` and `AbstractBackendUpdatableServer` identify
independent support for system and runtime maintenance. Both share the
`AbstractUpdatableServer` interface defining `check_updates()` and
`apply_updates()`. A capability must be advertised as well as implemented;
inheriting Docker code does not give K3s runtime update support. Reports include
separate `system_supported` and `backend_supported` flags. Unsupported apply
scopes fail before opening a server connection; `all` requires both capabilities.
`UpdateReport` carries package candidates, holds, backend support, reboot status,
and compatibility steps. The application layer exposes these through
`ProjectWorkspace.check_server_updates()` and `apply_server_updates()` for both
frontends.

Ubuntu providers can override `update_fixes()` to return code-owned `UpdateFix`
entries. Each entry has a stable ID, description, `before` or `after` phase,
method name, and optional package-name filter. Empty filters apply to every
nonempty transaction. Hooks receive the current privileged connection and must
be idempotent and raise on failure. Before hooks run after successful simulation;
a failure prevents installation. After hooks run only after successful APT
installation. Hooks are reapplied as needed rather than recorded as completed
forever, allowing configuration repair after drift. Arbitrary project-supplied
shell fixes are not executed.

Docker uses a dedicated systemd drop-in to retain the existing MLOX minimum API
compatibility setting before its runtime packages change, then verifies that
Docker is active afterwards. The drop-in preserves unrelated administrator
files. These steps can restart Docker and are displayed in check results.

## Update versus upgrade

MLOX uses **system_updatable** and **backend_updatable** to advertise support,
and **update** for installed
package maintenance within configured repositories. APT itself calls metadata
refresh `update` and package version changes `upgrade`; MLOX's operation includes
both. This matches [APT's documented package operations](https://manpages.ubuntu.com/manpages/noble/man8/apt-get.8.html).

An update does not promise semantic-version compatibility: a third-party
repository can publish a new major package version. OS release migrations,
repository/channel changes, and coordinated Kubernetes minor-version changes
belong to a future explicit upgrade workflow. No `upgradable` capability is
introduced until those workflows have their own planning and migration rules.
