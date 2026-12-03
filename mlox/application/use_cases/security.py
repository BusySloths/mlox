"""Low-impact connectivity checks for a single selected project server."""

from __future__ import annotations

import socket
import time
from datetime import datetime, timezone
from ipaddress import ip_address, ip_network

from mlox.application.result import OperationResult
from mlox.firewall_grants import ssh_client_address


SAFE_TCP_PORTS = (22, 80, 443, 3000, 5000, 5432, 8080, 8443, 9000)
COMMON_PORT_DESCRIPTIONS = {
    22: "SSH", 80: "HTTP", 443: "HTTPS", 3000: "Common web application",
    5000: "Common application / registry", 5432: "PostgreSQL",
    8080: "Alternate HTTP", 8443: "Alternate HTTPS", 9000: "Common application / storage API",
}


def describe_scanner_firewall_access(server) -> str:
    """Report live trust using the client address observed by the selected host."""
    if not callable(getattr(server, "firewall_status", None)):
        return "Firewall access: unavailable for this server."
    try:
        status = server.firewall_status()
        if status.active is False and not status.error:
            return "MLOX firewall: inactive."
        if status.active is not True or status.error:
            return f"Firewall access: unknown ({status.error or 'status unavailable'})."
        with server.get_server_connection() as connection:
            result = connection.run('printf \'%s\' "$SSH_CONNECTION"', hide=True,
                                    warn=False, pty=False, timeout=10)
            address = ip_address(ssh_client_address(result.stdout))
        matches = [source for source in status.trusted_sources
                   if address in ip_network(source, strict=False)]
        now = datetime.now(timezone.utc)
        grants = [grant for grant in status.temporary_grants or ()
                  if ip_address(grant.address) == address and grant.expires_at > now]
        prefix = f"MLOX firewall: active. SSH-observed client IP: {address}. "
        if matches:
            access = f"Whitelisted by {', '.join(matches)}."
        elif status.previous_policy:
            access = "Whitelist status unknown for legacy firewall rules."
        else:
            access = "Not on the permanent whitelist."
        if grants:
            access += " Active temporary access grant."
        elif status.temporary_grants is None:
            access += " Temporary access status unavailable."
        else:
            access += " No active temporary access grant."
        return prefix + access + " Scan traffic may use a different IP or route."
    except Exception as exc:
        return f"Firewall access: unknown ({exc})."


def check_common_tcp_ports(server, *, services=(), timeout: float = 0.4) -> OperationResult:
    """Probe common ports and registered service ports on one selected server."""

    host = str(getattr(server, "ip", "") or "").strip()
    if not host:
        return OperationResult(False, 1, "The selected server has no address to check.")

    firewall_access = describe_scanner_firewall_access(server)

    descriptions = {port: [COMMON_PORT_DESCRIPTIONS[port]] for port in SAFE_TCP_PORTS}
    ssh_port = getattr(server, "port", 22)
    try:
        ssh_port = int(ssh_port)
        if 1 <= ssh_port <= 65535:
            descriptions.setdefault(ssh_port, []).append("Server SSH")
    except (ValueError, TypeError):
        pass
    # Include registered ports even if the cached service state is stale.
    for service in services:
        for label, value in (getattr(service, "service_ports", {}) or {}).items():
            try:
                port = int(value)
            except (ValueError, TypeError):
                continue
            if 1 <= port <= 65535:
                description = f"{getattr(service, 'name', 'Service')}: {label}"
                descriptions.setdefault(port, []).append(description)

    rows: list[dict[str, object]] = []
    for port in sorted(descriptions):
        started = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                state = "open"
        except (OSError, TimeoutError):
            state = "closed or filtered"
        rows.append({"port": port, "description": "; ".join(dict.fromkeys(descriptions[port])),
                     "state": state, "milliseconds": round((time.monotonic() - started) * 1000)})
        time.sleep(0.05)
    return OperationResult(
        True,
        0,
        f"Checked {len(rows)} TCP ports on {host} from this computer. "
        "Trusted IPs and temporary firewall grants can allow access that other computers do not have.",
        {"host": host, "ports": rows, "firewall_access": firewall_access},
    )
