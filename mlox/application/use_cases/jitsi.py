"""Manage Jitsi meeting organizers in the service's persistent Prosody store."""
from mlox.application.result import OperationResult
from mlox.services.jitsi.docker import JitsiDockerService


def organizer_operation(project, *, name, action, username="", password="", public_url=None):
    service = project.infrastructure.get_service(name)
    if not isinstance(service, JitsiDockerService):
        return OperationResult(False, 1, "Jitsi service not found.")
    bundle = project.infrastructure.get_bundle_by_service(service)
    if bundle is None or service.state == "un-initialized":
        return OperationResult(False, 1, "Set up Jitsi before managing meeting organizers.")
    try:
        with bundle.server.get_server_connection() as conn:
            if action == "apply":
                options = {} if public_url is None else {"public_url": public_url}
                service.apply_organizer_access(conn, **options)
                backend = service.service_urls.get("Web UI", "")
                return OperationResult(
                    True, 0, f"Organizer configuration verified for {backend or service.name}. "
                    "Test a new room in a private browser window.",
                    {"backend": backend, "public_url": service.public_url},
                )
            if action == "list":
                return OperationResult(True, 0, "Meeting organizers retrieved.",
                                       {"organizers": service.list_organizers(conn)})
            service.manage_organizer(conn, action=action, username=username, password=password)
        verb = {"add": "added", "reset": "password reset", "remove": "removed"}[action]
        return OperationResult(True, 0, f"Meeting organizer {username}: {verb}.")
    except (ValueError, RuntimeError) as exc:
        return OperationResult(False, 1, str(exc))
    except Exception:
        return OperationResult(False, 1, "Could not connect to Jitsi to manage meeting organizers.")
