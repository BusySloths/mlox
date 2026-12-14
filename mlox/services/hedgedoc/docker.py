"""HedgeDoc collaborative Markdown editor behind a socket-free Traefik TLS proxy."""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field

from mlox.services.catalog_apps.docker import CatalogAppDockerService


@dataclass
class HedgeDocDockerService(CatalogAppDockerService):
    """Run HedgeDoc with HTTPS via Traefik and a bundled PostgreSQL database.

    The TLS modes (self-signed, managed, letsencrypt) are inherited from the
    curated application runtime. HedgeDoc keeps its own default account
    system (local sign-up with email/password); no administrator is created
    and registration is left unlocked.
    """

    db_password: str = field(default="", repr=False)

    def __post_init__(self):
        super().__post_init__()
        if not self.db_password:
            self.db_password = secrets.token_urlsafe(24)
        self.compose_service_names = {"HedgeDoc": self._container(), "Traefik": f"mlox-app-proxy-{self.port}"}

    def _container(self) -> str:
        return f"mlox-app-{self.port}"

    def _service_env(self) -> str:
        return f"HEDGEDOC_DB_PASSWORD={self.db_password}\n"

    def _configuration(self, conn):
        host, config, dynamic, files = super()._configuration(conn)
        app = config["services"]["app"]
        app.setdefault("environment", {}).update({
            "CMD_DOMAIN": host,
            "CMD_PROTOCOL_USESSL": "true",
            "CMD_URL_ADDPORT": "true",
            "CMD_HSTS_ENABLE": "true",
        })
        return host, config, dynamic, files

    def get_secrets(self):
        return {}
