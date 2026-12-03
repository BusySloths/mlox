"""Shared server update operations for CLI and TUI adapters."""

from dataclasses import asdict

from mlox.application.result import OperationResult
from mlox.contracts.servers import supported_update_scopes


def server_updates(project, *, ip: str, apply: bool = False, scope: str = "system",
                   packages: list[str] | None = None) -> OperationResult[dict]:
    bundle = project.infrastructure.get_bundle_by_ip(ip)
    if bundle is None:
        return OperationResult(False, 5, "Server not found or identifier is ambiguous.")
    server = bundle.server
    supported = set(supported_update_scopes(server))
    if not supported:
        return OperationResult(False, 13, "Selected server does not support package updates.")
    if apply:
        if scope not in {"system", "backend", "all"}:
            return OperationResult(False, 2, "Update scope must be system, backend, or all.")
        requested = {"system", "backend"} if scope == "all" else {scope}
        if not requested.issubset(supported):
            missing = ", ".join(sorted(requested - supported))
            return OperationResult(False, 13, f"Selected server does not support {missing} updates.")
    try:
        report = (server.apply_updates(scope=scope, packages=packages) if apply else server.check_updates())
    except ValueError as exc:
        return OperationResult(False, 2, str(exc))
    except Exception as exc:
        detail = " Updates or fixes may have partially applied; check again before retrying." if apply else ""
        return OperationResult(False, 12, f"Could not {'apply' if apply else 'check'} updates: {exc}.{detail}")
    count = len(report.packages)
    message = (f"Applied changes to {len(report.applied)} packages. " if apply else "")
    message += f"{count} package updates available."
    if report.reboot_required:
        message += " Reboot required (not performed automatically)."
    if report.backend_note:
        message += f" {report.backend_note}"
    return OperationResult(True, 0, message, {"server": server.ip, **asdict(report)})
