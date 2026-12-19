"""Jitsi Meet behind the shared HTTPS application proxy."""
from __future__ import annotations

import re
import shlex
import ipaddress
import secrets
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from invoke import Responder

from mlox.services.catalog_apps.docker import CatalogAppDockerService, _option


@dataclass
class JitsiDockerService(CatalogAppDockerService):
    """Run Jitsi with authenticated meeting organizers and guest participants."""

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

    @staticmethod
    def _organizer_name(username):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", username):
            raise ValueError("Organizer usernames need 1-64 lowercase letters, digits, underscores or hyphens.")
        return username

    def _organizer_command(self, conn, command, *, password=None):
        self._refresh_container_names()
        container = shlex.quote(self.compose_service_names["prosody"])
        # Wait for the Prosody prompt: eagerly streaming a password can feed it
        # to sudo instead. Fabric supplies its own separate sudo-password watcher.
        watchers = []
        if password is not None:
            watchers = [
                Responder(pattern=r"Enter new password: ?", response=password + "\n"),
                Responder(pattern=r"Retype new password: ?", response=password + "\n"),
            ]
        try:
            result = conn.sudo(
                f"docker exec -i {container} {command}", hide=True, warn=True,
                pty=False, in_stream=False, echo_stdin=False, watchers=watchers, timeout=30,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Organizer operation failed ({type(exc).__name__}); check the Prosody container and SSH connection."
            ) from None
        if result.exited:
            detail = str(result.stderr or "") + "\n" + str(result.stdout or "")
            detail = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", detail)
            if password:
                detail = detail.replace(password, "[redacted]")
            detail = detail.removeprefix("[sudo] password: ").strip()[:1000]
            raise RuntimeError(
                f"Organizer operation failed (exit {result.exited}): "
                + (detail or "No command output; check the account and apply organizer access first.")
            )
        return result.stdout.strip()

    def list_organizers(self, conn):
        command = ("sh -c " + shlex.quote(
            "if [ -d /config/data/meet%2ejitsi/accounts ]; then "
            "find /config/data/meet%2ejitsi/accounts -maxdepth 1 -type f -name '*.dat' -printf '%f\n'; fi"
        ))
        output = self._organizer_command(conn, command)
        return sorted(unquote(line[:-4]) for line in output.splitlines() if line.endswith(".dat"))

    def manage_organizer(self, conn, *, action, username, password=""):
        username = self._organizer_name(username)
        verbs = {"add": "adduser", "reset": "passwd", "remove": "deluser"}
        if action not in verbs:
            raise ValueError("Unknown meeting organizer action.")
        if action != "remove" and (len(password) < 12 or len(password) > 1024
                                   or any(ord(char) < 32 or ord(char) == 127 for char in password)):
            raise ValueError("Organizer passwords must be 12-1024 characters without control characters.")
        # Unbuffered prompts are needed when Docker exec has no TTY.
        command = ("stdbuf -o0 -e0 prosodyctl --config /config/prosody.cfg.lua "
                   + verbs[action] + " " + shlex.quote(username + "@meet.jitsi"))
        self._organizer_command(conn, command, password=password if action != "remove" else None)

    def apply_organizer_access(self, conn):
        """Reconcile an existing deployment with organizer-only meeting creation."""
        self.setup(conn)
        self.spin_up(conn)
