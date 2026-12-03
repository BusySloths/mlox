"""Server capability contracts."""

from enum import StrEnum


class ServerCapability(StrEnum):
    """User-facing server capabilities advertised by configs and classes."""

    SYSTEM_UPDATABLE = "system_updatable"
    BACKEND_UPDATABLE = "backend_updatable"
    HEALTH = "health"
    LOGS = "logs"
    GIT = "git"
    FIREWALL = "firewall"
    TUNNEL = "tunnel"
    INITIAL_AUTH_PASSWORD = "initial_auth_password"
    TERMINAL = "terminal"
    NATIVE = "native"
    DOCKER = "docker"
    KUBERNETES = "kubernetes"
    LOCAL = "local"
    CONNECTOR = "connector"
