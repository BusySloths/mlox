"""Jitsi Meet behind the shared HTTPS application proxy."""
from __future__ import annotations

import ipaddress
import secrets
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from mlox.services.catalog_apps.docker import CatalogAppDockerService, _option


@dataclass
class JitsiDockerService(CatalogAppDockerService):
    """Run Jitsi with open rooms and a directly published UDP media endpoint."""

    public_url: str = ""
    jvb_udp: str | int = 10000
    jicofo_password: str = field(default="", repr=False)
    jvb_password: str = field(default="", repr=False)

    def __post_init__(self):
        super().__post_init__()
        self.public_url = _option(self.public_url).rstrip("/")
        if self.public_url:
            parsed = urlsplit(self.public_url)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.path or parsed.query or parsed.fragment):
                raise ValueError("Jitsi public URL must be an HTTPS origin without a path or credentials.")
            if parsed.port is not None and not 1 <= parsed.port <= 65535:
                raise ValueError("Invalid Jitsi public URL port.")
        self._refresh_container_names()
        self.jvb_udp = int(self.jvb_udp)
        if not 1 <= self.jvb_udp <= 65535:
            raise ValueError("JVB UDP port must be between 1 and 65535.")
        self.jicofo_password = self.jicofo_password or secrets.token_urlsafe(24)
        self.jvb_password = self.jvb_password or secrets.token_urlsafe(24)
        self.service_ports["JVB UDP"] = self.jvb_udp

    def _refresh_container_names(self):
        self.compose_service_names = {
            "app": f"mlox-app-{self.port}",
            **{name: f"mlox-app-{self.port}-{name}" for name in ("prosody", "jicofo", "jvb")},
            "traefik": f"mlox-app-proxy-{self.port}",
        }

    def check(self, conn):
        # Deserialization restores init=False fields after __post_init__, including
        # the two-container mapping saved by the original implementation.
        self._refresh_container_names()
        result = super().check(conn)
        if result["status"] != "running":
            result["detail"] = "Container states: " + ", ".join(
                f"{name}={state}" for name, state in result["services"].items()
            )
        return result

    def _service_env(self):
        return (f"JICOFO_AUTH_PASSWORD={self.jicofo_password}\n"
                f"JVB_AUTH_PASSWORD={self.jvb_password}\n")

    def _configuration(self, conn):
        host, config, dynamic, files = super()._configuration(conn)
        # Media always advertises the server address, even with a DNS web URL.
        address = str(ipaddress.ip_address(str(conn.host)))
        public_host = f"[{host}]" if ":" in host else host
        url = self.public_url or f"https://{public_host}:{self.port}"
        for name in ("app", "prosody", "jicofo", "jvb"):
            config["services"][name]["environment"]["PUBLIC_URL"] = url
        bridge = config["services"]["jvb"]
        bridge["ports"] = [f"{self.jvb_udp}:{self.jvb_udp}/udp"]
        bridge["environment"].update({
            "JVB_PORT": str(self.jvb_udp),
            "JVB_ADVERTISE_IPS": address,
        })
        return host, config, dynamic, files

    def spin_up(self, conn):
        super().spin_up(conn)
        # Compose starts processes; health polling establishes readiness.
        self.state = "starting"
        return True
