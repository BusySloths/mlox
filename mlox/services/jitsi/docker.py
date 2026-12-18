"""Jitsi Meet behind the shared HTTPS application proxy."""
from __future__ import annotations

import ipaddress
import secrets
from dataclasses import dataclass, field

from mlox.services.catalog_apps.docker import CatalogAppDockerService


@dataclass
class JitsiDockerService(CatalogAppDockerService):
    """Run Jitsi with open rooms and a directly published UDP media endpoint."""

    jvb_udp: str | int = 10000
    jicofo_password: str = field(default="", repr=False)
    jvb_password: str = field(default="", repr=False)

    def __post_init__(self):
        super().__post_init__()
        self.jvb_udp = int(self.jvb_udp)
        if not 1 <= self.jvb_udp <= 65535:
            raise ValueError("JVB UDP port must be between 1 and 65535.")
        self.jicofo_password = self.jicofo_password or secrets.token_urlsafe(24)
        self.jvb_password = self.jvb_password or secrets.token_urlsafe(24)
        self.service_ports["JVB UDP"] = self.jvb_udp

    def _service_env(self):
        return (f"JICOFO_AUTH_PASSWORD={self.jicofo_password}\n"
                f"JVB_AUTH_PASSWORD={self.jvb_password}\n")

    def _configuration(self, conn):
        host, config, dynamic, files = super()._configuration(conn)
        # Media always advertises the server address, even with a DNS web URL.
        address = str(ipaddress.ip_address(str(conn.host)))
        public_host = f"[{host}]" if ":" in host else host
        url = f"https://{public_host}:{self.port}"
        for name in ("app", "prosody", "jicofo", "jvb"):
            config["services"][name]["environment"]["PUBLIC_URL"] = url
        bridge = config["services"]["jvb"]
        bridge["ports"] = [f"{self.jvb_udp}:{self.jvb_udp}/udp"]
        bridge["environment"].update({
            "JVB_PORT": str(self.jvb_udp),
            "JVB_ADVERTISE_IPS": address,
        })
        return host, config, dynamic, files
