"""Declarative CLI contract for server workspace operations."""

from __future__ import annotations

from mlox.cli.common import parse_kv
from mlox.cli.generation import CliParameter, WorkspaceCommand
from mlox.cli.rendering.results import (
    config_table_renderer,
    render_message,
    render_server_list,
    render_server_command,
    render_inspection,
    render_service_logs,
    render_updates,
)


SERVER_COMMANDS = (
    WorkspaceCommand(
        name="templates",
        method="list_server_configs",
        help="List all available server templates without opening a project.",
        renderer=config_table_renderer("Server Templates"),
        scope="class",
        parameters=(CliParameter("substrings", "Match every substring against template IDs",
                                 kind="argument", annotation=list[str], default=None),),
    ),
    WorkspaceCommand(
        name="update-check", method="check_server_updates",
        help="Refresh metadata and list system and backend package updates.",
        parameters=(CliParameter("ip", "Server address, unique suffix, or bundle name", kind="argument"),),
        renderer=render_updates,
    ),
    WorkspaceCommand(
        name="update", method="apply_server_updates",
        help="Apply repository package updates and compatibility fixes; services may restart.",
        parameters=(
            CliParameter("ip", "Server address, unique suffix, or bundle name", kind="argument"),
            CliParameter("scope", "system, backend, or all (default: system)"),
            CliParameter("package", "Update only this package; repeat to select several", target="packages",
                         declarations=("--package",), annotation=list[str], default=[],
                         transform=lambda value: value or None),
        ),
        renderer=render_updates,
    ),
    WorkspaceCommand(
        name="logs", method="server_logs", help="Show recent server logs.",
        parameters=(
            CliParameter("ip", "Server IP, unique suffix, or bundle name", kind="argument"),
            CliParameter("label", "Server log source"),
            CliParameter("tail", "Number of log lines to return"),
        ),
        renderer=render_service_logs,
    ),
    *(
        WorkspaceCommand(
            name=f"{action}-ssh-key",
            method=f"{action}_server_ssh_key",
            help=f"{action.capitalize()} a public key for the managed server account.",
            parameters=(
                CliParameter("ip", "Server IP, hostname, unique suffix, or bundle name"),
                CliParameter("public_key", "Complete OpenSSH public key (quote the value)"),
            ),
            renderer=render_message,
        )
        for action in ("add", "remove")
    ),
    WorkspaceCommand(name="inspect", method="inspect_server", help="Inspect a server by UUID, address, unique suffix, or bundle name.",
        parameters=(CliParameter("identifier", "Server UUID, address, unique suffix, or bundle name", kind="argument"),), renderer=render_inspection),
    WorkspaceCommand(
        name="exec",
        method="execute_server_command",
        help="Run a non-interactive SSH command on a project server.",
        parameters=(
            CliParameter("ip", "Server IP, hostname, unique suffix, or bundle name"),
            CliParameter("command", "Shell command to execute"),
            CliParameter("sudo", "Run using the managed sudo credential"),
            CliParameter("timeout", "Command timeout in seconds"),
        ),
        renderer=render_server_command,
        render_failure=True,
    ),
    WorkspaceCommand(
        name="list",
        method="list_servers",
        help="List all servers registered in the project infrastructure.",
        renderer=render_server_list,
    ),
    WorkspaceCommand(
        name="add",
        method="add_server",
        help="Register a new server in the current project.",
        parameters=(
            CliParameter(
                "server_template",
                "Server catalog ID, quoted substrings, template path, or legacy Ubuntu suffix",
                target="template_path",
            ),
            CliParameter("ip", "IP or hostname of the server"),
            CliParameter("port", "SSH port of the server", default=22),
            CliParameter("root_user", "Initial root user", default="root"),
            CliParameter(
                "root_pw",
                "Root password",
                target="root_password",
                prompt=True,
                hide_input=True,
                show_default=False,
            ),
            CliParameter(
                "param",
                "Additional template parameter in the form KEY=VALUE",
                target="extra_params",
                declarations=("--param",),
                annotation=list[str],
                default=[],
                transform=parse_kv,
            ),
        ),
        renderer=render_message,
    ),
    WorkspaceCommand(
        name="setup",
        method="setup_server",
        help="Run the setup routine on a server.",
        parameters=(
            CliParameter("ip", "Server IP, hostname, unique suffix, or bundle name", kind="argument"),
        ),
        renderer=render_message,
    ),
    WorkspaceCommand(
        name="teardown",
        method="teardown_server",
        help="Tear down a server and remove it from the infrastructure.",
        parameters=(
            CliParameter("ip", "Server IP, hostname, unique suffix, or bundle name", kind="argument"),
        ),
        renderer=render_message,
    ),
    WorkspaceCommand(
        name="save-key",
        method="save_server_key",
        help="Save a server key file for local access.",
        parameters=(
            CliParameter("ip", "Server IP, hostname, unique suffix, or bundle name", kind="argument"),
            CliParameter(
                "output",
                "Path to store the encrypted key file",
                target="output_path",
            ),
        ),
        renderer=render_message,
    ),
)


SERVER_CONFIG_COMMANDS = (
    WorkspaceCommand(
        name="list",
        method="list_server_configs",
        help="List available server configuration templates.",
        renderer=config_table_renderer("Server Configs"),
        scope="class",
        parameters=(CliParameter("substrings", "Match every substring against template IDs",
                                 kind="argument", annotation=list[str], default=None),),
    ),
)
