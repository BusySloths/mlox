"""Forgejo private Git forge behind a socket-free Traefik TLS proxy."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import shlex
from dataclasses import dataclass, field

from mlox.execution import TaskGroup
from mlox.services.catalog_apps.docker import CatalogAppDockerService, _option

_ADMIN_USER_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")


@dataclass
class ForgejoDockerService(CatalogAppDockerService):
    """Run Forgejo with HTTPS via Traefik and Git over a published SSH port.

    The TLS modes (self-signed, managed, letsencrypt) are inherited from the
    curated application runtime. Forgejo's built-in OpenSSH server is published
    directly on ``ssh_port`` so repositories can be cloned with deploy keys.
    The web installer is locked; an administrator is created on start.
    """

    # Anonymous API and pages return 403/redirects with REQUIRE_SIGNIN_VIEW;
    # /api/healthz stays public and reports database readiness.
    health_path = "/api/healthz"

    ssh_port: str | int = 2222
    admin_user: str = "mlox-admin"
    admin_password: str = field(default="", repr=False)

    def __post_init__(self):
        super().__post_init__()
        self.ssh_port = int(_option(str(self.ssh_port), "2222"))
        self.admin_user = _option(self.admin_user, "mlox-admin")
        if not _ADMIN_USER_PATTERN.fullmatch(self.admin_user) or self.admin_user.lower() == "admin":
            raise ValueError("Invalid Forgejo administrator username.")
        if not self.admin_password:
            # URL-safe alphabet: safe in Compose env files and shell arguments.
            self.admin_password = secrets.token_urlsafe(24)
        self.service_ports["SSH"] = self.ssh_port
        self.compose_service_names = {"Forgejo": self._container(), "Traefik": f"mlox-app-proxy-{self.port}"}

    def _container(self) -> str:
        return f"mlox-app-{self.port}"

    def _derived(self, label: str) -> bytes:
        return hmac.new(self.admin_password.encode(), f"mlox-forgejo-{label}".encode(), hashlib.sha256).digest()

    def _service_env(self) -> str:
        jwt_secret = base64.urlsafe_b64encode(self._derived("jwt")).decode().rstrip("=")
        return (
            f"FORGEJO_ADMIN_USER={self.admin_user}\n"
            f"FORGEJO_ADMIN_PASSWORD={self.admin_password}\n"
            f"FORGEJO_SECRET_KEY={self._derived('secret-key').hex()}\n"
            f"FORGEJO_INTERNAL_TOKEN={self._derived('internal-token').hex()}\n"
            f"FORGEJO_JWT_SECRET={jwt_secret}\n"
        )

    def _configuration(self, conn):
        host, config, dynamic, files = super()._configuration(conn)
        app = config["services"]["app"]
        app["ports"] = [f"{self.ssh_port}:22"]
        app.setdefault("environment", {}).update({
            "FORGEJO__server__DOMAIN": host,
            "FORGEJO__server__SSH_DOMAIN": host,
            "FORGEJO__server__SSH_PORT": str(self.ssh_port),
            "FORGEJO__server__ROOT_URL": f"https://{host}:{self.port}/",
        })
        return host, config, dynamic, files

    def setup(self, conn):
        super().setup(conn)
        host = self.service_urls["Web UI"].split("://", 1)[1].rsplit(":", 1)[0]
        self.service_urls["Git SSH"] = f"ssh://git@{host}:{self.ssh_port}"

    def spin_up(self, conn):
        result = self.compose_up(conn)
        self._ensure_admin(conn)
        return result

    def _ensure_admin(self, conn, attempts: int = 90) -> None:
        """Create the administrator once Forgejo accepts CLI commands.

        Credentials are read from the container environment so they never
        appear in the recorded command history.
        """
        script = (
            'forgejo admin user list --admin | awk \'NR>1 {print $2}\' | grep -qxF "$MLOX_ADMIN_USER" '
            '|| forgejo admin user create --admin --username "$MLOX_ADMIN_USER" '
            '--password="$MLOX_ADMIN_PASSWORD" --email "$MLOX_ADMIN_USER@forgejo.invalid" '
            "--must-change-password=false"
        )
        exec_cmd = f"docker exec -u git {shlex.quote(self._container())} sh -c {shlex.quote(script)}"
        loop = f"for i in $(seq 1 {int(attempts)}); do {exec_cmd} && echo MLOX_FORGEJO_ADMIN_READY && exit 0; sleep 2; done; exit 1"
        result = self.exec.execute(conn, f"sh -c {shlex.quote(loop)}", group=TaskGroup.CONTAINER_RUNTIME, sudo=True)
        if "MLOX_FORGEJO_ADMIN_READY" not in str(result or ""):
            self.state = "error"
            raise RuntimeError("Forgejo did not become ready to create the administrator account.")

    def get_secrets(self):
        if not self.admin_password:
            return {}
        return {
            "forgejo_admin_credentials": {
                "username": self.admin_user,
                "password": self.admin_password,
                "url": self.service_urls.get("Web UI", ""),
                "ssh_url": self.service_urls.get("Git SSH", ""),
            }
        }
