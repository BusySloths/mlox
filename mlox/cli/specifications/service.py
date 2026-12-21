"""Declarative CLI contract for service workspace operations."""

from __future__ import annotations

from mlox.cli.common import parse_kv
from mlox.cli.generation import CliParameter, WorkspaceCommand
from mlox.cli.rendering.results import (
    config_table_renderer,
    render_message,
    render_service_identity,
    render_service_list,
    render_service_logs,
    render_inspection,
)


SERVICE_COMMANDS = (
    WorkspaceCommand(
        name="templates",
        method="list_service_configs",
        help="List all available service templates without opening a project.",
        renderer=config_table_renderer("Service Templates"),
        scope="class",
        parameters=(CliParameter("substrings", "Match every substring against template IDs",
                                 kind="argument", annotation=list[str], default=None),),
    ),
    WorkspaceCommand(
        name="jitsi-organizers", method="list_jitsi_organizers",
        help="List approved meeting organizers on Jitsi.", renderer=render_inspection,
        parameters=(CliParameter("name", "Jitsi service name"),),
    ),
    WorkspaceCommand(
        name="jitsi-organizer-add", method="add_jitsi_organizer",
        help="Add an approved Jitsi meeting organizer.", renderer=render_message,
        parameters=(CliParameter("name", "Jitsi service name"),
                    CliParameter("username", "Meeting organizer username"),
                    CliParameter("organizer_password", "Organizer password", target="password",
                                 prompt=True, hide_input=True, show_default=False)),
    ),
    WorkspaceCommand(
        name="jitsi-organizer-password", method="reset_jitsi_organizer_password",
        help="Reset a Jitsi meeting organizer password.", renderer=render_message,
        parameters=(CliParameter("name", "Jitsi service name"),
                    CliParameter("username", "Meeting organizer username"),
                    CliParameter("organizer_password", "Organizer password", target="password",
                                 prompt=True, hide_input=True, show_default=False)),
    ),
    WorkspaceCommand(
        name="jitsi-organizer-remove", method="remove_jitsi_organizer",
        help="Remove a Jitsi meeting organizer account.", renderer=render_message,
        parameters=(CliParameter("name", "Jitsi service name"),
                    CliParameter("username", "Meeting organizer username")),
    ),
    WorkspaceCommand(
        name="jitsi-organizer-access", method="apply_jitsi_organizer_access",
        help="Apply organizer authentication to an existing Jitsi deployment.", renderer=render_message,
        parameters=(CliParameter("name", "Jitsi service name"),
                    CliParameter("public_url", "Browser-facing HTTPS origin when using a gateway")),
    ),
    WorkspaceCommand(name="proxy-routes", method="list_proxy_routes", help="List routes on a Docker reverse proxy.",
        parameters=(CliParameter("name", "Proxy service name"),), renderer=render_inspection),
    WorkspaceCommand(name="proxy-route-add", method="add_proxy_route", help="Add a live route to a Docker reverse proxy.",
        parameters=(CliParameter("name", "Proxy service name"), CliParameter("hostname", "Public hostname"),
                    CliParameter("backend", "Backend URL; omitted to use the selected app endpoint"),
                    CliParameter("tls_mode", "Public TLS: self-signed, letsencrypt, or managed"),
                    CliParameter("insecure_backend", "Disable backend TLS certificate verification"),
                    CliParameter("backend_host", "Optional backend Host header"),
                    CliParameter("service_uuid", "Optional UUID of the relayed mlox service"),
                    CliParameter("tls_secret_manager_uuid", "Managed certificate secret-manager UUID"),
                    CliParameter("tls_secret_name", "Managed certificate secret name")), renderer=render_message),
    WorkspaceCommand(name="proxy-certificate-retry", method="retry_proxy_certificate",
        help="Retry missing Let's Encrypt certificate issuance for a route without restarting the gateway.",
        parameters=(CliParameter("name", "Proxy service name"),
                    CliParameter("hostname", "Route hostname")), renderer=render_message),
    WorkspaceCommand(name="proxy-route-remove", method="remove_proxy_route", help="Remove a live proxy route.",
        parameters=(CliParameter("name", "Proxy service name"), CliParameter("hostname", "Public hostname")), renderer=render_message),
    WorkspaceCommand(name="inspect", method="inspect_service", help="Inspect a service by UUID or name.",
        parameters=(CliParameter("identifier", "Service UUID or name", kind="argument"),), renderer=render_inspection),
    WorkspaceCommand(
        name="list",
        method="list_services",
        help="List services across all servers in the project.",
        renderer=render_service_list,
    ),
    WorkspaceCommand(
        name="add",
        method="add_service",
        help="Add a new service to an existing server.",
        parameters=(
            CliParameter("server_ip", "Server IP, unique IP suffix, or bundle name"),
            CliParameter("template_id", "Service template ID or quoted substrings"),
            CliParameter(
                "param",
                "Additional template parameter in the form KEY=VALUE",
                target="params",
                declarations=("--param",),
                annotation=list[str],
                default=[],
                transform=parse_kv,
            ),
        ),
        renderer=render_service_identity,
    ),
    WorkspaceCommand(
        name="setup",
        method="setup_service",
        help="Run the setup routine for a service.",
        parameters=(CliParameter("name", "Service name", kind="argument"),),
        renderer=render_service_identity,
    ),
    WorkspaceCommand(
        name="teardown",
        method="teardown_service",
        help="Remove a service from the infrastructure.",
        parameters=(CliParameter("name", "Service name", kind="argument"),),
        renderer=render_message,
    ),
    WorkspaceCommand(
        name="logs",
        method="service_logs",
        help="Show recent logs for a service.",
        parameters=(
            CliParameter("name", "Service UUID or name", kind="argument"),
            CliParameter("label", "Service log label to fetch logs for"),
            CliParameter("tail", "Number of log lines to return"),
        ),
        renderer=render_service_logs,
    ),
)


SERVICE_CONFIG_COMMANDS = (
    WorkspaceCommand(
        name="list",
        method="list_service_configs",
        help="List available service configuration templates.",
        renderer=config_table_renderer("Service Configs"),
        scope="class",
        parameters=(CliParameter("substrings", "Match every substring against template IDs",
                                 kind="argument", annotation=list[str], default=None),),
    ),
)
