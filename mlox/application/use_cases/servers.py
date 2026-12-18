from __future__ import annotations

import json
import logging
import shlex
from datetime import datetime
from typing import Any, Dict, Optional

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import load_ssh_public_key

from mlox.application.payloads import (
    BundleData,
    ConfigSummary,
    ListConfigsData,
    ListServersData,
    ServerHealthData,
    ServerCommandData,
    ServerOperationData,
    ServerSummary,
    ServiceLogsData,
)
from mlox.config import AmbiguousTemplateError, filter_config_substrings
from mlox.application.result import OperationResult
from mlox.config import load_all_server_configs
from mlox.infra import Bundle
from mlox.logs import supports_logs
from mlox.project.state import WorkspaceState
from mlox.server import ServerCapability
from mlox.terminal import (
    TerminalLaunchError,
    launch_external_ssh_terminal,
    resolve_ssh_launch_spec,
)
from mlox.utils import dataclass_to_dict

logger = logging.getLogger(__name__)


def server_logs(
    project: WorkspaceState, *, ip: str, label: str | None = None, tail: int = 200
) -> OperationResult[ServiceLogsData]:
    """Retrieve logs from a server that advertises the logs capability."""
    bundle = project.infrastructure.get_bundle_by_ip(ip)
    if not bundle:
        return OperationResult(False, 5, "Server not found in infrastructure.")
    server = bundle.server
    if not supports_logs(server):
        return OperationResult(False, 13, "Selected server does not support logs.")
    if tail < 1:
        return OperationResult(False, 2, "Log tail must be positive.")
    labels = server.log_labels()
    chosen = label or (labels[0] if labels else None)
    if not chosen:
        return OperationResult(False, 9, "No log sources available for this server.")
    if chosen not in labels:
        return OperationResult(False, 2, f"Unknown server log source: {chosen}")
    try:
        with server.get_server_connection() as conn:
            logs = server.log_tail(conn, label=chosen, tail=tail)
    except Exception as exc:
        return OperationResult(False, 12, f"Could not fetch server logs: {exc}")
    return OperationResult(True, 0, "Fetched server logs.", {"logs": logs})


def execute_server_command(
    project: WorkspaceState, *, ip: str, command: str, sudo: bool = False,
    timeout: int = 60,
) -> OperationResult[ServerCommandData]:
    """Execute a non-interactive command using the project's managed SSH identity."""
    from invoke.exceptions import CommandTimedOut

    bundle = project.infrastructure.get_bundle_by_ip(ip)
    if not bundle:
        return OperationResult(False, 5, "Server not found in infrastructure.")
    if ServerCapability.TERMINAL.value not in _server_capability_names(bundle.server):
        return OperationResult(False, 13, "The selected server does not support SSH commands.")
    if not command.strip() or timeout <= 0:
        return OperationResult(False, 2, "Command must be nonempty and timeout must be positive.")
    try:
        with bundle.server.get_server_connection() as conn:
            run = conn.sudo if sudo else conn.run
            result = run(command, hide=True, warn=True, pty=False, in_stream=False, timeout=timeout)
        exit_code = result.exited
        data: ServerCommandData = {
            "stdout": result.stdout.removeprefix("[sudo] password: ") if sudo else result.stdout,
            "stderr": result.stderr.removeprefix("[sudo] password: ") if sudo else result.stderr,
            "exit_code": exit_code, "timed_out": False,
        }
        return OperationResult(
            exit_code == 0, exit_code if exit_code else 0,
            "Command completed." if exit_code == 0 else f"Command exited with status {exit_code}.", data,
        )
    except CommandTimedOut as exc:
        return OperationResult(False, 124, f"Command timed out after {timeout} seconds.", {
            "stdout": exc.result.stdout, "stderr": exc.result.stderr,
            "exit_code": None, "timed_out": True,
        })
    except Exception as exc:
        logger.warning("Server command failed: %s", type(exc).__name__)
        return OperationResult(False, 1, f"Could not execute server command ({type(exc).__name__}).")


def list_servers(project: WorkspaceState) -> OperationResult[ListServersData]:
    payload: list[ServerSummary] = [
        {
            "ip": bundle.server.ip,
            "bundle_name": getattr(bundle, "name", ""),
            "ssh_username": (
                (
                    getattr(bundle.server.mlox_user, "name", None)
                    if getattr(bundle.server, "mlox_user", None)
                    else getattr(bundle.server, "root", None)
                )
                if ServerCapability.TERMINAL.value in _server_capability_names(bundle.server)
                else None
            ),
            "uuid": getattr(bundle.server, "uuid", None),
            "capabilities": sorted(_server_capability_names(bundle.server)),
            "state": getattr(bundle.server, "state", "unknown"),
            "service_count": len(bundle.services),
            "service_config_id": getattr(bundle.server, "service_config_id", None),
            "port": getattr(bundle.server, "port", None),
            "discovered": getattr(bundle.server, "discovered", None),
            "backend": getattr(bundle.server, "backend", None) or [],
        }
        for bundle in project.infrastructure.bundles
    ]
    message = "No servers found." if not payload else "Servers retrieved successfully."
    return OperationResult(True, 0, message, {"servers": payload})


def add_server(
    project: WorkspaceState,
    load_server_config,
    *,
    template_path: str,
    ip: str,
    port: int,
    root_user: str,
    root_password: str,
    extra_params: Optional[Dict[str, str]] = None,
) -> OperationResult[BundleData]:
    try:
        config = load_server_config(template_path)
    except AmbiguousTemplateError as exc:
        return OperationResult(False, 3, str(exc))
    if config is None:
        return OperationResult(False, 3, "Server template not found.")
    params = {
        "${MLOX_IP}": ip,
        "${MLOX_PORT}": str(port),
        "${MLOX_ROOT}": root_user,
        "${MLOX_ROOT_PW}": root_password,
    }
    if extra_params:
        params.update(extra_params)

    server = config.instantiate_server(params=params)
    if not server:
        return OperationResult(False, 4, "Failed to instantiate server.")
    infra = project.infrastructure
    if any(bundle.server.ip == server.ip for bundle in infra.bundles):
        return OperationResult(False, 4, "Server already exists.")
    if not server.test_connection():
        return OperationResult(False, 4, "Could not connect to server.")

    infra.configs[config.id] = config
    bundle = Bundle(name=server.ip, server=server)
    infra.bundles.append(bundle)
    server.discovered = datetime.now().isoformat()
    return OperationResult(True, 0, f"Added server {ip}.", {"bundle": bundle})


def setup_server(project: WorkspaceState, *, ip: str) -> OperationResult[ServerOperationData]:
    bundle = project.infrastructure.get_bundle_by_ip(ip)
    if not bundle:
        return OperationResult(False, 5, "Server not found in infrastructure.")
    bundle.server.setup()
    if getattr(bundle.server, "state", "unknown") == "un-initialized":
        return OperationResult(
            False,
            6,
            f"Server {ip} setup did not complete; server is still un-initialized.",
            {"bundle": bundle, "server": bundle.server},
        )
    backend_result = _ensure_runtime_backend_running(bundle.server, ip)
    if backend_result is not None:
        backend_result.data = {
            **(backend_result.data or {}),
            "bundle": bundle,
            "server": bundle.server,
        }
        return backend_result
    return OperationResult(
        True,
        0,
        f"Server {ip} set up.",
        {"bundle": bundle, "server": bundle.server},
    )


def _ensure_runtime_backend_running(server, ip: str) -> OperationResult | None:
    """Verify runtime backends that are expected to have an active daemon."""

    backend = {str(item) for item in (getattr(server, "backend", None) or [])}
    runtime_backend = backend & {
        "docker",
        "kubernetes",
        "k3s",
        "kubernetes-agent",
        "k3s-agent",
    }
    if not runtime_backend:
        return None

    status_result = _runtime_backend_status(server, ip)
    if not status_result.success:
        return status_result
    status = status_result.data.get("backend_status", {}) if status_result.data else {}
    if status.get("backend.is_running") is True:
        return None

    setup_backend = getattr(server, "setup_backend", None)
    if callable(setup_backend):
        try:
            setup_backend()
        except Exception as exc:
            return OperationResult(
                False,
                7,
                f"Server {ip} setup completed, but backend setup failed: {exc}",
                {"backend_status": status},
            )

    status_result = _runtime_backend_status(server, ip)
    if not status_result.success:
        return status_result
    status = status_result.data.get("backend_status", {}) if status_result.data else {}
    if status.get("backend.is_running") is True:
        return None

    return OperationResult(
        False,
        8,
        f"Server {ip} setup completed, but backend is not running.",
        {"backend_status": status},
    )


def _runtime_backend_status(server, ip: str) -> OperationResult:
    capabilities = getattr(server, "capabilities", set()) or set()
    get_health = getattr(server, "get_health", None)
    if ServerCapability.HEALTH in capabilities and callable(get_health):
        try:
            status = get_health()
        except Exception as exc:
            return OperationResult(
                False,
                10,
                f"Server {ip} setup completed, but health check failed: {exc}",
            )
        return OperationResult(
            True,
            0,
            "Server health retrieved.",
            {"backend_status": status or {}},
        )

    get_backend_status = getattr(server, "get_backend_status", None)
    if not callable(get_backend_status):
        return OperationResult(
            False,
            9,
            f"Server {ip} setup completed, but backend status is unavailable.",
        )
    try:
        status = get_backend_status()
    except Exception as exc:
        return OperationResult(
            False,
            10,
            f"Server {ip} setup completed, but backend status check failed: {exc}",
        )
    return OperationResult(
        True,
        0,
        "Backend status retrieved.",
        {"backend_status": status or {}},
    )


def teardown_server(project: WorkspaceState, *, ip: str) -> OperationResult[None]:
    infra = project.infrastructure
    bundle = infra.get_bundle_by_ip(ip)
    if not bundle:
        return OperationResult(False, 5, "Server not found in infrastructure.")
    teardown_error = None
    try:
        bundle.server.teardown()
    except Exception as exc:
        teardown_error = exc
        logger.warning("Server %s teardown failed: %s", ip, exc)
    for service in bundle.services:
        service.clear_service_lookup()
    infra.bundles.remove(bundle)
    if teardown_error is not None:
        return OperationResult(
            True,
            0,
            f"Server {ip} removed from infrastructure, but teardown failed: "
            f"{teardown_error}",
        )
    return OperationResult(True, 0, f"Server {ip} removed from infrastructure.")


def save_server_key(
    project: WorkspaceState,
    save_json,
    password: str,
    *,
    ip: str,
    output_path: str,
) -> OperationResult[None]:
    bundle = project.infrastructure.get_bundle_by_ip(ip)
    if not bundle:
        return OperationResult(False, 5, "Server not found in infrastructure.")
    save_json(dataclass_to_dict(bundle.server), output_path, password, True)
    return OperationResult(True, 0, f"Saved key for {ip} to {output_path}.")


def list_server_configs(list_configs, substrings=None) -> OperationResult[ListConfigsData]:
    payload: list[ConfigSummary] = [
        {"id": cfg.id, "path": cfg.path} for cfg in filter_config_substrings(list_configs(), substrings)
    ]
    message = "No server configs found." if not payload else "Server configs retrieved."
    return OperationResult(True, 0, message, {"configs": payload})


def browse_server_templates(
    list_configs=None,
) -> OperationResult:
    """Return server template config objects for UI browsing."""

    list_configs = list_configs or load_all_server_configs
    configs = list(list_configs())
    message = (
        "No server templates found." if not configs else "Server templates loaded."
    )
    return OperationResult(True, 0, message, {"configs": configs})


def resolve_server_template_setup(
    infra,
    config,
    *,
    ui: str = "tui",
    handler: str = "setup",
) -> OperationResult:
    """Resolve a server-template setup handler for UI adapters."""

    if not config:
        return OperationResult(False, 20, "No server template selected.")

    callable_setup = config.get_ui_handler(ui, handler)
    if not callable(callable_setup):
        return OperationResult(
            False,
            21,
            "Selected server template does not provide a TUI setup form.",
        )

    try:
        setup = callable_setup(infra, config)
    except Exception as exc:
        return OperationResult(False, 22, f"Failed to load server setup form: {exc}")

    if setup is None:
        return OperationResult(
            False,
            23,
            "Selected server template did not return setup fields.",
        )
    return OperationResult(True, 0, "Loaded server setup form.", {"setup": setup})


def materialize_server_template_params(setup, values, infra) -> OperationResult:
    """Convert setup form values to template placeholder parameters."""

    if not setup:
        return OperationResult(False, 24, "No server setup form is available.")
    try:
        params = setup.params(values, infra)
    except Exception as exc:
        return OperationResult(False, 25, f"Failed to prepare server parameters: {exc}")
    return OperationResult(
        True,
        0,
        "Prepared server parameters.",
        {"params": params},
    )


def add_server_from_template(
    workspace, config, params: Dict[str, str]
) -> OperationResult:
    """Add a server template to an open workspace through the workspace adapter."""

    if not workspace:
        return OperationResult(False, 26, "Project workspace is unavailable.")
    add_from_config = getattr(workspace, "add_server_from_config", None)
    if not callable(add_from_config):
        return OperationResult(
            False,
            27,
            "Project workspace cannot add server templates.",
        )
    try:
        return add_from_config(config, params or {})
    except Exception as exc:
        return OperationResult(False, 28, f"Failed to add server: {exc}")


def setup_bundle(workspace, bundle) -> OperationResult:
    """Initialize a bundle's server through an open workspace."""

    if not workspace:
        return OperationResult(False, 29, "Project workspace is unavailable.")
    server = getattr(bundle, "server", None)
    ip = getattr(server, "ip", "")
    if not bundle or not server or not ip:
        return OperationResult(False, 30, "No bundle server selected.")
    setup = getattr(workspace, "setup_server", None)
    if not callable(setup):
        return OperationResult(False, 31, "Project workspace cannot set up bundles.")
    try:
        result = setup(ip=ip)
    except Exception as exc:
        return OperationResult(False, 32, f"Failed to set up bundle: {exc}")
    if not result.success and getattr(result, "code", None) == 5:
        current_bundle = _current_bundle_for_server(workspace, bundle)
        current_server = getattr(current_bundle, "server", None)
        current_ip = getattr(current_server, "ip", "")
        if current_bundle is not bundle and current_ip and current_ip != ip:
            try:
                result = setup(ip=current_ip)
                bundle = current_bundle
            except Exception as exc:
                return OperationResult(False, 32, f"Failed to set up bundle: {exc}")
    if result.success:
        data = dict(result.data or {})
        data["bundle"] = data.get("bundle") or _current_bundle_for_server(
            workspace,
            bundle,
        )
        result.data = data
    return result


def _current_bundle_for_server(workspace, fallback_bundle):
    """Return the current workspace bundle after setup, even if server IP changed."""

    infra = getattr(workspace, "infrastructure", None)
    server = getattr(fallback_bundle, "server", None)
    server_uuid = getattr(server, "uuid", None)
    if infra and server_uuid:
        for candidate in getattr(infra, "bundles", []) or []:
            candidate_server = getattr(candidate, "server", None)
            if getattr(candidate_server, "uuid", None) == server_uuid:
                return candidate
    return fallback_bundle


def remove_bundle(workspace, bundle) -> OperationResult:
    """Remove a bundle's server through an open workspace."""

    if not workspace:
        return OperationResult(False, 33, "Project workspace is unavailable.")
    server = getattr(bundle, "server", None)
    ip = getattr(server, "ip", "")
    if not bundle or not server or not ip:
        return OperationResult(False, 34, "No bundle server selected.")
    teardown = getattr(workspace, "teardown_server", None)
    if not callable(teardown):
        return OperationResult(False, 35, "Project workspace cannot remove bundles.")
    try:
        return teardown(ip=ip)
    except Exception as exc:
        return OperationResult(False, 36, f"Failed to remove bundle: {exc}")


def open_server_terminal(
    server,
    launcher=None,
) -> OperationResult:
    """Open an external terminal for a server selection."""

    if not server:
        return OperationResult(False, 12, "No server selected.")
    terminal_capability = can_open_server_terminal(server)
    if not terminal_capability.success:
        return terminal_capability
    launcher = launcher or launch_external_ssh_terminal
    try:
        launched = launcher(server)
    except TerminalLaunchError as exc:
        return OperationResult(False, 13, str(exc))

    return OperationResult(
        True,
        0,
        f"Opened SSH terminal for {getattr(server, 'ip', 'server')}.",
        {"launch": launched},
    )


def can_open_server_terminal(server) -> OperationResult:
    """Return whether the selected server can open an interactive SSH terminal."""

    if not server:
        return OperationResult(False, 12, "No server selected.")
    if ServerCapability.TERMINAL.value not in _server_capability_names(server):
        return OperationResult(
            False,
            13,
            "The selected server does not support terminal login.",
        )
    try:
        resolve_ssh_launch_spec(server)
    except TerminalLaunchError as exc:
        return OperationResult(False, 13, str(exc))

    return OperationResult(
        True,
        0,
        f"SSH terminal is available for {getattr(server, 'ip', 'server')}.",
        {"server": server},
    )


def server_has_health(server) -> bool:
    """Return whether a server advertises live health checks."""

    if not server:
        return False
    if ServerCapability.HEALTH.value in _server_capability_names(server):
        return callable(getattr(server, "get_health", None))
    return False


def check_server_health(
    server, *, no_cache: bool = True
) -> OperationResult[ServerHealthData]:
    """Run a server health check and update the server state from the response."""

    if not server:
        return OperationResult(False, 37, "No server selected.")
    if not server_has_health(server):
        return OperationResult(
            False,
            38,
            "Selected server does not provide health checks.",
        )

    try:
        health = server.get_health(no_cache=no_cache)
    except Exception as exc:
        return OperationResult(False, 39, f"Failed to check server health: {exc}")

    if not isinstance(health, dict):
        return OperationResult(
            False,
            40,
            "Selected server returned invalid health data.",
        )

    _update_server_state_from_health(server, health)
    status = str(health.get("status") or getattr(server, "state", "unknown"))
    return OperationResult(
        True,
        0,
        f"Server health checked: {status}.",
        {"server": server, "health": health},
    )


def check_server_health_in_workspace(workspace, server) -> OperationResult:
    """Check server health through an open workspace adapter when available."""

    if not workspace:
        return OperationResult(False, 41, "Project workspace is unavailable.")
    if not server:
        return OperationResult(False, 37, "No server selected.")

    check_health = getattr(workspace, "check_server_health", None)
    if callable(check_health):
        try:
            return check_health(ip=str(getattr(server, "ip", "")))
        except Exception as exc:
            return OperationResult(False, 42, f"Failed to check server health: {exc}")

    return check_server_health(server)


def _update_server_state_from_health(server, health: Dict[str, Any]) -> None:
    state = str(health.get("state") or health.get("status") or "").strip()
    if state not in {
        "un-initialized",
        "no-backend",
        "starting",
        "running",
        "shutdown",
        "unknown",
    }:
        if health.get("healthy") is True:
            state = "running"
        elif health.get("healthy") is False:
            state = "unknown"
    if state:
        try:
            setattr(server, "state", state)
        except Exception:
            pass


def _server_capability_names(server) -> set[str]:
    return {
        capability.value if hasattr(capability, "value") else str(capability)
        for capability in getattr(server, "capabilities", set())
    }


def get_server_runtime_info(server, *, no_cache: bool = True) -> OperationResult:
    """Collect server and backend information for UI adapters."""

    if not server:
        return OperationResult(False, 14, "No server selected.")

    data: Dict[str, Any] = {}
    errors: list[str] = []

    server_info = get_server_info(server, no_cache=no_cache)
    if server_info.success:
        data.update(server_info.data or {})
    else:
        errors.append(server_info.message)

    backend_info = get_backend_info(server)
    if backend_info.success:
        data.update(backend_info.data or {})
    else:
        errors.append(backend_info.message)

    if errors and "server_info" not in data and "backend_info" not in data:
        return OperationResult(
            False,
            15,
            "Failed to load server information: " + "; ".join(errors),
            {"errors": errors},
        )

    if errors:
        data["errors"] = errors
    return OperationResult(True, 0, "Loaded server information.", data)


def get_server_info(server, *, no_cache: bool = True) -> OperationResult:
    """Collect host/server information for UI adapters."""

    if not server:
        return OperationResult(False, 14, "No server selected.")

    try:
        return OperationResult(
            True,
            0,
            "Loaded server information.",
            {"server_info": server.get_server_info(no_cache=no_cache)},
        )
    except Exception as exc:
        return OperationResult(False, 15, f"Failed to load server info: {exc}")


def get_backend_info(server) -> OperationResult:
    """Collect backend status information for UI adapters."""

    if not server:
        return OperationResult(False, 14, "No server selected.")

    backend_info = getattr(server, "get_backend_info", None)
    if not callable(backend_info):
        backend_info = getattr(server, "get_backend_status", None)

    if callable(backend_info):
        try:
            return OperationResult(
                True,
                0,
                "Loaded backend information.",
                {"backend_info": backend_info()},
            )
        except Exception as exc:
            return OperationResult(False, 15, f"Failed to load backend info: {exc}")

    return OperationResult(
        True, 0, "No backend information available.", {"backend_info": {}}
    )


def add_server_ssh_key(
    project: WorkspaceState, *, ip: str, public_key: str
) -> OperationResult[dict[str, Any]]:
    """Authorize a public key for the server's managed SSH account."""
    return _update_server_ssh_key(project, ip=ip, public_key=public_key, remove=False)


def remove_server_ssh_key(
    project: WorkspaceState, *, ip: str, public_key: str
) -> OperationResult[dict[str, Any]]:
    """Revoke a public key while preserving the managed SSH identity."""
    return _update_server_ssh_key(project, ip=ip, public_key=public_key, remove=True)


def _public_key_identity(public_key: str) -> tuple[str, str]:
    if any(char in public_key for char in ("\n", "\r", "\x00")):
        raise ValueError("Expected a single public key line.")
    parts = public_key.split()
    if len(parts) < 2:
        raise ValueError("Expected an OpenSSH public key.")
    load_ssh_public_key(" ".join(parts[:2]).encode("ascii"))
    return parts[0], parts[1]


def _update_server_ssh_key(project, *, ip, public_key, remove):
    bundle = project.infrastructure.get_bundle_by_ip(ip)
    if not bundle:
        return OperationResult(False, 5, "Server not found in infrastructure.")
    server = bundle.server
    if ServerCapability.TERMINAL.value not in _server_capability_names(server):
        return OperationResult(False, 13, "The selected server does not support SSH access.")
    try:
        identity = _public_key_identity(public_key)
    except (ValueError, TypeError, UnicodeError, UnsupportedAlgorithm):
        # Cryptography also rejects unsupported key algorithms.
        return OperationResult(False, 2, "Invalid OpenSSH public key.")
    if remove:
        managed_key = getattr(getattr(server, "remote_user", None), "ssh_pub_key", "")
        try:
            managed_identity = _public_key_identity(managed_key)
        except Exception:
            return OperationResult(False, 2, "Cannot verify the managed SSH key; refusing removal.")
        if identity == managed_identity:
            return OperationResult(False, 2, "Cannot remove mlox's managed SSH access key.")
    script = (
        _AUTHORIZED_KEYS_SCRIPT
        + f"\nupdate({public_key.strip()!r}, {identity!r}, {remove!r})"
    )
    try:
        with server.get_server_connection() as conn:
            result = conn.run(
                "python3 -c " + shlex.quote(script), hide=True, warn=True,
                pty=False, in_stream=False, timeout=30,
            )
        if result.exited:
            return OperationResult(False, 1, "Could not update SSH authorized_keys.")
        data = json.loads(result.stdout)
    except Exception as exc:
        logger.warning("SSH key update failed: %s", type(exc).__name__)
        return OperationResult(False, 1, "Could not update SSH authorized_keys.")
    action = "removed" if remove else "added"
    if data["changed"]:
        message = f"SSH key {action} for {data['username']} on {ip}."
    else:
        status = "absent" if remove else "authorized"
        message = f"SSH key already {status} for {data['username']} on {ip}."
    return OperationResult(True, 0, message, data)


_AUTHORIZED_KEYS_SCRIPT = r'''import fcntl
import getpass
import json
import os
from pathlib import Path
import shlex


def update(key, identity, remove):
    directory = Path.home() / ".ssh"
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    path = directory / "authorized_keys"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        os.fchmod(stream.fileno(), 0o600)
        lines = stream.read().splitlines(keepends=True)
        def matches(line):
            if line.lstrip().startswith("#"):
                return False
            try:
                fields = shlex.split(line, comments=False)
            except ValueError:
                return False
            return any(tuple(fields[i:i+2]) == identity for i in (0, 1))
        present = any(matches(line) for line in lines)
        changed = present if remove else not present
        if changed:
            if remove:
                text = "".join(line for line in lines if not matches(line))
            else:
                text = "".join(lines)
                text += ("\n" if text and not text.endswith("\n") else "") + key + "\n"
            stream.seek(0)
            stream.write(text)
            stream.truncate()
            stream.flush()
            os.fsync(stream.fileno())
    print(json.dumps({"changed": changed, "username": getpass.getuser()}))
'''
