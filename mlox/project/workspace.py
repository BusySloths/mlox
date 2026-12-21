"""Public runtime API for one encrypted MLOX project workspace."""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Dict, Mapping, Optional, TypeVar

from mlox.application.payloads import (
    BundleData,
    ListConfigsData,
    ListModelsData,
    ListServersData,
    ListServicesData,
    ServerHealthData,
    ServerCommandData,
    ServerOperationData,
    ServiceData,
    ServiceHealthData,
    ServiceLogsData,
)
from mlox.application.result import OperationResult
from mlox.application.use_cases import docker_proxy, jitsi, firewall, models, project, servers, services
from mlox.config import (
    ServiceConfig,
    get_stacks_path,
    load_all_server_configs,
    load_all_service_configs,
    load_config,
    load_service_config_by_id,
    resolve_config_substrings,
)
from mlox.infra import Infrastructure
from mlox.project.entries import Entry
from mlox.project.operations import (
    OperationsAgent,
    OperationsAgentMessage,
    OperationsAgentProposal,
    OperationsAgentRun,
    OperationsEvent,
)
from mlox.project.repository import SqlCipherRepository
from mlox.project.secrets import (
    EmbeddedSecretManager,
    SecretManagerDescriptor,
    UnavailableSecretManager,
)
from mlox.project.state import WorkspaceState
from mlox.secret_manager import AbstractSecretManager
from mlox.service import AbstractSecretManagerService, AbstractService
from mlox.utils import save_to_json

DEFAULT_MLSERVER_TEMPLATE_ID = "mlflow-mlserver-3.8.1-docker"
T = TypeVar("T")


class ProjectWorkspace:
    """Loaded project state, persistence boundary, and application API."""

    def __init__(
        self,
        repository: SqlCipherRepository,
        state: WorkspaceState,
    ) -> None:
        self._repository = repository
        self._state = state
        self._embedded_secrets = EmbeddedSecretManager(repository)
        self._secrets = self._resolve_secret_manager()

    @property
    def name(self) -> str:
        """Return the project display name."""

        return self._state.name

    @name.setter
    def name(self, value: str) -> None:
        self._state.name = value

    @property
    def descr(self) -> str:
        """Return the project description."""

        return self._state.descr

    @descr.setter
    def descr(self, value: str) -> None:
        self._state.descr = value

    @property
    def version(self) -> str:
        """Return the persisted project schema version."""

        return self._state.version

    @version.setter
    def version(self, value: str) -> None:
        self._state.version = value

    @property
    def infrastructure(self) -> Infrastructure:
        """Return the live infrastructure graph for this workspace."""

        return self._state.infrastructure

    @property
    def id(self) -> str:
        """Return the stable project identifier."""

        return self._state.id

    @property
    def created_at(self) -> str:
        """Return the project creation timestamp."""

        return self._state.created_at

    @property
    def last_opened_at(self) -> str:
        """Return the timestamp of the most recent persisted workspace update."""

        return self._state.last_opened_at

    @property
    def data_source_id(self) -> str:
        """Return the configured project data-source identifier."""

        return self._state.data_source_id

    @property
    def data_source_kind(self) -> str:
        """Return the configured project data-source implementation kind."""

        return self._state.data_source_kind

    @property
    def data_source_location(self) -> str:
        """Return the configured project data-source location."""

        return self._state.data_source_location

    @property
    def data_source_config(self) -> Mapping[str, Any]:
        """Return a read-only view of the project data-source configuration."""

        return MappingProxyType(self._state.data_source_config)

    @property
    def path(self) -> Path:
        """Return the resolved path of the encrypted project file."""

        return self._repository.path

    @property
    def secrets(self) -> AbstractSecretManager:
        """Return the active project secret manager."""

        return self._secrets

    @property
    def secret_manager_kind(self) -> str:
        """Return the persisted secret-manager selection kind."""

        return self._state.secret_manager_kind

    @property
    def secret_manager_service_uuid(self) -> str | None:
        """Return the selected service secret-manager UUID, when applicable."""

        return self._state.secret_manager_service_uuid

    @property
    def secret_manager_status(self) -> str:
        """Return ``available`` when the selected secret manager is working."""

        return "available" if self.secrets.is_working() else "unavailable"

    @property
    def active_secret_manager_name(self) -> str:
        """Return a user-facing name for the selected secret manager."""

        if self.secret_manager_kind == "embedded":
            return "Embedded Project Storage"
        service_uuid = self.secret_manager_service_uuid
        service = (
            self.infrastructure.get_service_by_uuid(service_uuid)
            if service_uuid
            else None
        )
        if isinstance(service, AbstractSecretManagerService):
            return service.name
        return f"Missing service ({service_uuid or 'unknown'})"

    @classmethod
    def open(
        cls,
        path: str,
        password: str,
    ) -> "ProjectWorkspace":
        """Open an existing encrypted project file."""

        repository = SqlCipherRepository(path, password).open()
        return cls(repository, repository.load())

    @classmethod
    def create(
        cls,
        path: str,
        password: str,
    ) -> "ProjectWorkspace":
        """Create and open a new encrypted project file."""

        repository = SqlCipherRepository.create(path, password)
        return cls(repository, repository.load())

    @classmethod
    def can_open(cls, path: str, password: str) -> bool:
        """Return whether an existing project can be opened with ``password``."""

        try:
            SqlCipherRepository(path, password).open()
            return True
        except Exception:
            return False

    def commit(self) -> None:
        """Atomically persist the current metadata and infrastructure state."""

        self._state.touch()
        self._repository.save(self._state)

    def reload(self) -> "ProjectWorkspace":
        """Discard in-memory changes and reload the persisted project state."""

        self._state = self._repository.load()
        self._secrets = self._resolve_secret_manager()
        return self

    # ------------------------------------------------------------------
    # Knowledge-base entries (thin persistence pass-throughs)
    # ------------------------------------------------------------------

    def list_entries(self, kind: str | None = None) -> list[Entry]:
        """List knowledge-base entries, optionally filtered by kind."""

        return self._repository.list_entries(kind)

    def get_entry(self, entry_id: str) -> Entry | None:
        """Return a knowledge-base entry by identifier, or ``None``."""

        return self._repository.get_entry(entry_id)

    def find_entry_by_title(self, title: str, kind: str | None = None) -> Entry | None:
        """Find a knowledge-base entry by title and optional kind."""

        return self._repository.find_entry_by_title(title, kind)

    def save_entry(self, entry: Entry) -> Entry:
        """Create or update a knowledge-base entry and return the saved value."""

        return self._repository.save_entry(entry)

    def delete_entry(self, entry_id: str) -> None:
        """Delete a knowledge-base entry by identifier."""

        self._repository.delete_entry(entry_id)

    def record_operations_event(self, event: OperationsEvent) -> OperationsEvent:
        """Append an immutable project operations event."""

        return self._repository.record_operations_event(event)

    def list_operations_events(self, limit: int = 200) -> list[OperationsEvent]:
        """List the newest persisted project operations events."""

        return self._repository.list_operations_events(limit)

    # ------------------------------------------------------------------
    # Operations team workspace (profiles, work, conversation, proposals)
    # ------------------------------------------------------------------

    def save_operations_agent(self, agent: OperationsAgent) -> OperationsAgent:
        """Create or update an Operations team profile in this project."""

        return self._repository.save_operations_agent(agent)

    def list_operations_agents(self) -> list[OperationsAgent]:
        """List configurable Operations team profiles."""

        return self._repository.list_operations_agents()

    def archive_operations_agent(self, agent_id: str) -> bool:
        """Archive an Operations profile while retaining its history."""

        return self._repository.archive_operations_agent(agent_id)

    def set_operations_agent_status(self, agent_id: str, status: str) -> bool:
        """Enable or disable a configurable Operations agent profile."""

        return self._repository.set_operations_agent_status(agent_id, status)

    def save_operations_agent_run(self, run: OperationsAgentRun) -> OperationsAgentRun:
        """Create or update an Operations agent work item."""

        return self._repository.save_operations_agent_run(run)

    def list_operations_agent_runs(
        self, agent_id: str, limit: int = 50
    ) -> list[OperationsAgentRun]:
        """List newest work items for one Operations agent."""

        return self._repository.list_operations_agent_runs(agent_id, limit)

    def record_operations_agent_message(
        self, message: OperationsAgentMessage
    ) -> OperationsAgentMessage:
        """Append an immutable message to an Operations agent work item."""

        return self._repository.record_operations_agent_message(message)

    def list_operations_agent_messages(
        self, agent_id: str, limit: int = 100
    ) -> list[OperationsAgentMessage]:
        """List newest conversation and evidence messages for one agent."""

        return self._repository.list_operations_agent_messages(agent_id, limit)

    def save_operations_agent_proposal(
        self, proposal: OperationsAgentProposal
    ) -> OperationsAgentProposal:
        """Create or update a reviewable Operations agent proposal."""

        return self._repository.save_operations_agent_proposal(proposal)

    def list_operations_agent_proposals(
        self, agent_id: str, limit: int = 50
    ) -> list[OperationsAgentProposal]:
        """List newest reviewable proposals for one Operations agent."""

        return self._repository.list_operations_agent_proposals(agent_id, limit)

    def _resolve_secret_manager(self) -> AbstractSecretManager:
        if self._state.secret_manager_kind == "embedded":
            return self._embedded_secrets

        service_uuid = self._state.secret_manager_service_uuid
        if not service_uuid:
            return UnavailableSecretManager(
                "",
                "The project selects a service secret manager without a service UUID.",
            )
        service = self.infrastructure.get_service_by_uuid(service_uuid)
        if not isinstance(service, AbstractSecretManagerService):
            return UnavailableSecretManager(
                service_uuid,
                f"Selected secret-manager service {service_uuid} is unavailable.",
            )
        try:
            manager = service.get_secret_manager(self.infrastructure)
            if not manager.is_working():
                return UnavailableSecretManager(
                    service_uuid,
                    f"Selected secret-manager service {service.name} is unavailable.",
                )
            return manager
        except Exception as exc:
            return UnavailableSecretManager(
                service_uuid,
                f"Selected secret-manager service {service.name} is unavailable: {exc}",
            )

    def list_secret_managers(self) -> list[SecretManagerDescriptor]:
        """Describe embedded and service-backed secret managers in the project."""

        descriptors = [
            SecretManagerDescriptor(
                id="embedded",
                name="Embedded Project Storage",
                kind="embedded",
                service_uuid=None,
                is_active=self.secret_manager_kind == "embedded",
                is_available=True,
                supports_keyfile_export=False,
                manager=self._embedded_secrets,
            )
        ]
        for service in self.infrastructure.services():
            if not isinstance(service, AbstractSecretManagerService):
                continue
            is_active = (
                self.secret_manager_kind == "service"
                and self.secret_manager_service_uuid == service.uuid
            )
            descriptors.append(
                SecretManagerDescriptor(
                    id=service.uuid,
                    name=service.name,
                    kind="service",
                    service_uuid=service.uuid,
                    is_active=is_active,
                    is_available=(
                        not isinstance(self._secrets, UnavailableSecretManager)
                        if is_active
                        else None
                    ),
                    supports_keyfile_export=(
                        self._secrets.supports_keyfile_export
                        if is_active
                        else False
                    ),
                    manager=self._secrets if is_active else None,
                    service=service,
                )
            )
        active_uuid = self.secret_manager_service_uuid
        if (
            self.secret_manager_kind == "service"
            and active_uuid
            and not any(item.service_uuid == active_uuid for item in descriptors)
        ):
            manager = UnavailableSecretManager(
                active_uuid,
                f"Selected secret-manager service {active_uuid} is unavailable.",
            )
            descriptors.append(
                SecretManagerDescriptor(
                    id=active_uuid,
                    name=f"Missing service ({active_uuid})",
                    kind="service",
                    service_uuid=active_uuid,
                    is_active=True,
                    is_available=False,
                    supports_keyfile_export=False,
                    manager=manager,
                )
            )
        return descriptors

    def probe_secret_manager(self, manager_id: str) -> SecretManagerDescriptor:
        """Probe one secret manager and return its current availability."""

        if manager_id == "embedded":
            descriptor = SecretManagerDescriptor(
                id="embedded",
                name="Embedded Project Storage",
                kind="embedded",
                service_uuid=None,
                is_active=self.secret_manager_kind == "embedded",
                is_available=True,
                supports_keyfile_export=False,
                manager=self._embedded_secrets,
            )
        else:
            service = self.infrastructure.get_service_by_uuid(manager_id)
            if not isinstance(service, AbstractSecretManagerService):
                if (
                    self.secret_manager_kind == "service"
                    and self.secret_manager_service_uuid == manager_id
                ):
                    manager = UnavailableSecretManager(
                        manager_id,
                        f"Selected secret-manager service {manager_id} is unavailable.",
                    )
                    return SecretManagerDescriptor(
                        id=manager_id,
                        name=f"Missing service ({manager_id})",
                        kind="service",
                        service_uuid=manager_id,
                        is_active=True,
                        is_available=False,
                        supports_keyfile_export=False,
                        manager=manager,
                    )
                raise ValueError(f"Secret manager {manager_id} was not found.")
            try:
                manager = (
                    self._secrets
                    if self.secret_manager_service_uuid == manager_id
                    else service.get_secret_manager(self.infrastructure)
                )
            except Exception as exc:
                manager = UnavailableSecretManager(manager_id, str(exc))
            descriptor = SecretManagerDescriptor(
                id=manager_id,
                name=service.name,
                kind="service",
                service_uuid=manager_id,
                is_active=(
                    self.secret_manager_kind == "service"
                    and self.secret_manager_service_uuid == manager_id
                ),
                is_available=None,
                supports_keyfile_export=manager.supports_keyfile_export,
                manager=manager,
                service=service,
            )
        try:
            if descriptor.manager is None:
                raise RuntimeError(
                    f"Secret manager {manager_id} could not be initialized."
                )
            available = descriptor.manager.is_working()
        except Exception:
            available = False
        return SecretManagerDescriptor(
            id=descriptor.id,
            name=descriptor.name,
            kind=descriptor.kind,
            service_uuid=descriptor.service_uuid,
            is_active=descriptor.is_active,
            is_available=available,
            supports_keyfile_export=descriptor.supports_keyfile_export,
            manager=descriptor.manager,
            service=descriptor.service,
        )

    def _switch_secret_manager(
        self,
        target: AbstractSecretManager,
        *,
        kind: str,
        service_uuid: str | None,
        migrate: bool,
    ) -> OperationResult[None]:
        if not target.is_working():
            return OperationResult(False, 16, "The selected secret manager is unavailable.")
        if (
            self.secret_manager_kind == kind
            and self.secret_manager_service_uuid == service_uuid
        ):
            return OperationResult(True, 0, "The selected secret manager is already active.")

        try:
            source_secrets = (
                self.secrets.list_secrets(keys_only=False) if migrate else {}
            )
            for name, value in source_secrets.items():
                target.save_secret(name, value)
            copied_keys = set(target.list_secrets(keys_only=True))
            missing = set(source_secrets) - copied_keys
            if missing:
                names = ", ".join(sorted(missing))
                return OperationResult(
                    False,
                    17,
                    f"Could not verify copied secrets: {names}.",
                )

            self._state.secret_manager_kind = kind
            self._state.secret_manager_service_uuid = service_uuid
            self.commit()
            self._secrets = target
            return OperationResult(True, 0, "Active secret manager updated.")
        except Exception as exc:
            self.reload()
            return OperationResult(False, 18, f"Could not switch secret manager: {exc}")

    def set_secret_manager(
        self,
        service_uuid: str,
        *,
        migrate: bool = True,
    ) -> OperationResult[None]:
        """Select a service-backed secret manager and optionally migrate secrets."""

        service = self.infrastructure.get_service_by_uuid(service_uuid)
        if not isinstance(service, AbstractSecretManagerService):
            return OperationResult(False, 8, "Secret-manager service not found.")
        try:
            target = service.get_secret_manager(self.infrastructure)
        except Exception as exc:
            return OperationResult(False, 16, f"Secret manager is unavailable: {exc}")
        return self._switch_secret_manager(
            target,
            kind="service",
            service_uuid=service_uuid,
            migrate=migrate,
        )

    def use_embedded_secret_manager(
        self,
        *,
        migrate: bool = True,
    ) -> OperationResult[None]:
        """Select embedded project storage and optionally migrate secrets."""

        return self._switch_secret_manager(
            self._embedded_secrets,
            kind="embedded",
            service_uuid=None,
            migrate=migrate,
        )

    def import_secrets(self, manager: AbstractSecretManager | None) -> None:
        """Import non-infrastructure secrets from another secret manager.

        This is an integration helper used while loading or migrating projects;
        callers normally use :attr:`secrets` or the secret-manager selection methods.
        """

        if manager is None or isinstance(manager, EmbeddedSecretManager):
            return
        for name, value in manager.list_secrets(keys_only=False).items():
            if name != "MLOX_CONFIG_INFRASTRUCTURE":
                self.secrets.save_secret(name, value)

    def _mutate(
        self, operation: Callable[[], OperationResult[T]]
    ) -> OperationResult[T]:
        try:
            result = operation()
            if not result.success:
                self.reload()
                return result
            self.commit()
            return result
        except Exception as exc:
            self.reload()
            return OperationResult(False, 1, f"Operation failed: {exc}")

    @staticmethod
    def _resolve_server_template(template: str) -> ServiceConfig | None:
        """Resolve a server ID, file, legacy Ubuntu suffix, or unique substrings."""

        configs = load_all_server_configs()
        for config in configs:
            if config.id == template:
                return config

        path = Path(template)
        candidates = [path]
        if not path.is_absolute():
            root = Path(get_stacks_path("mlox-server"))
            candidates.append(root / path)
            if "/" not in template and not template.endswith(".yaml"):
                candidates.append(root / "ubuntu" / f"mlox-server.{template}.yaml")
        for candidate in candidates:
            if candidate.is_file():
                return load_config(str(candidate.parent), "", candidate.name)
        return resolve_config_substrings(configs, template)

    def project_created(self) -> OperationResult[dict[str, "ProjectWorkspace"]]:
        """Return the standard successful result for a newly created workspace."""

        result = project.create_project(self._state)
        if result.success:
            result.data = {"workspace": self}
        return result

    def list_servers(self) -> OperationResult[ListServersData]:
        """List servers registered in the project infrastructure."""

        return servers.list_servers(self._state)

    def preview_server_firewall(self, *, ip: str) -> OperationResult[dict[str, Any]]:
        """Preview a server's default firewall policy without changing it."""
        bundle = self.infrastructure.get_bundle_by_ip(ip)
        if bundle is None:
            return OperationResult(False, 5, "Server not found or identifier is ambiguous.")
        return firewall.preview_firewall_policy(self.infrastructure, bundle)

    def grant_firewall_access(self, *, duration: str = "15m") -> OperationResult[dict[str, Any]]:
        """Grant this computer temporary access to all active project firewalls."""
        from mlox.application.firewall_client import firewall_client_id
        from mlox.application.use_cases.firewall_grants import grant_current_computer

        durations = {"15m": 900, "1h": 3600}
        if duration not in durations:
            return OperationResult(False, 2, "Duration must be 15m or 1h.")
        return grant_current_computer(self.infrastructure, grant_id=firewall_client_id(), duration_seconds=durations[duration])

    def revoke_firewall_access(self) -> OperationResult[dict[str, Any]]:
        """Remove only this computer's temporary grant from project firewalls."""
        from mlox.application.firewall_client import firewall_client_id
        from mlox.application.use_cases.firewall_grants import remove_computer_grant

        return remove_computer_grant(self.infrastructure, grant_id=firewall_client_id())

    def apply_server_firewall(self, *, ip: str) -> OperationResult[dict[str, Any]]:
        """Apply the selected server's saved policy draft."""
        bundle = self.infrastructure.get_bundle_by_ip(ip)
        if bundle is None:
            return OperationResult(False, 5, "Server not found or identifier is ambiguous.")
        result = firewall.apply_firewall_draft(bundle)
        if result.success:
            result.data["firewall"].pop("bundle_ref", None)
        return result

    def persist_server_firewall(self, *, ip: str) -> OperationResult[dict[str, Any]]:
        """Persist an applied firewall draft across server reboots."""
        bundle = self.infrastructure.get_bundle_by_ip(ip)
        if bundle is None:
            return OperationResult(False, 5, "Server not found or identifier is ambiguous.")
        result = firewall.persist_firewall_draft(bundle)
        if result.success:
            result.data["firewall"].pop("bundle_ref", None)
        return result

    def add_firewall_draft_source(self, *, ip: str, source: str) -> OperationResult[dict[str, Any]]:
        """Save a trusted source in the local firewall draft, without applying it."""
        return self._change_firewall_draft_source(ip, source, remove=False)

    def replace_firewall_draft_sources(self, *, ip: str, sources: list[str]) -> OperationResult[dict[str, Any]]:
        """Replace trusted sources in the saved draft without applying it."""
        bundle = self.infrastructure.get_bundle_by_ip(ip)
        if bundle is None:
            return OperationResult(False, 5, "Server not found or identifier is ambiguous.")
        return self._mutate(lambda: firewall.replace_firewall_draft_sources(bundle, sources))

    def remove_firewall_draft_source(self, *, ip: str, source: str) -> OperationResult[dict[str, Any]]:
        """Remove a source from the local firewall draft, without applying it."""
        return self._change_firewall_draft_source(ip, source, remove=True)

    def _change_firewall_draft_source(self, ip: str, source: str, *, remove: bool) -> OperationResult[dict[str, Any]]:
        bundle = self.infrastructure.get_bundle_by_ip(ip)
        if bundle is None:
            return OperationResult(False, 5, "Server not found or identifier is ambiguous.")
        return self._mutate(lambda: firewall.update_firewall_draft_source(bundle, source, remove=remove))

    def check_server_updates(self, *, ip: str) -> OperationResult[dict[str, Any]]:
        """Refresh package metadata and list system/backend updates separately."""
        from mlox.application.use_cases.updates import server_updates
        return server_updates(self._state, ip=ip)

    def apply_server_updates(
        self, *, ip: str, scope: str = "system", packages: list[str] | None = None,
    ) -> OperationResult[dict[str, Any]]:
        """Update installed packages in the selected scope, including compatibility fixes."""
        from mlox.application.use_cases.updates import server_updates
        return server_updates(self._state, ip=ip, apply=True, scope=scope, packages=packages)

    def server_logs(
        self, *, ip: str, label: str | None = None, tail: int = 200
    ) -> OperationResult[ServiceLogsData]:
        """Return recent logs for a server source."""
        return servers.server_logs(self._state, ip=ip, label=label, tail=tail)

    def inspect_project(self) -> OperationResult[dict[str, Any]]:
        """Return project identity and infrastructure counts."""
        return OperationResult(True, 0, "Project retrieved.", {
            "id": self.id, "name": self.name, "path": str(self.path),
            "version": self.version, "servers": len(self.infrastructure.bundles),
            "services": sum(len(b.services) for b in self.infrastructure.bundles),
        })

    def inspect_server(self, *, identifier: str) -> OperationResult[dict[str, Any]]:
        """Inspect a server by UUID, address, unique suffix, or bundle name."""
        result = self.list_servers()
        matches = [s for s in result.data["servers"] if identifier == s.get("uuid")]
        if not matches:
            bundle = self.infrastructure.get_bundle_by_ip(identifier)
            matches = [
                summary
                for current, summary in zip(self.infrastructure.bundles, result.data["servers"])
                if current is bundle
            ]
        if len(matches) != 1:
            return OperationResult(False, 5, "Server not found or identifier is ambiguous.")
        return OperationResult(True, 0, "Server retrieved.", {"server": matches[0]})

    def inspect_service(self, *, identifier: str) -> OperationResult[dict[str, Any]]:
        """Inspect a service by UUID or unique name."""
        result = self.list_services()
        matches = [s for s in result.data["services"] if identifier in (s.get("uuid"), s.get("name"))]
        if len(matches) != 1:
            return OperationResult(False, 8, "Service not found or identifier is ambiguous.")
        return OperationResult(True, 0, "Service retrieved.", {"service": matches[0]})

    def add_server_ssh_key(
        self, *, ip: str, public_key: str
    ) -> OperationResult[dict[str, Any]]:
        """Authorize a public key for the managed server account."""
        return servers.add_server_ssh_key(self._state, ip=ip, public_key=public_key)

    def remove_server_ssh_key(
        self, *, ip: str, public_key: str
    ) -> OperationResult[dict[str, Any]]:
        """Revoke a public key, preserving mlox's managed SSH key."""
        return servers.remove_server_ssh_key(self._state, ip=ip, public_key=public_key)

    def execute_server_command(
        self, *, ip: str, command: str, sudo: bool = False, timeout: int = 60
    ) -> OperationResult[ServerCommandData]:
        """Run a non-interactive command on a project server over SSH."""
        return servers.execute_server_command(
            self._state, ip=ip, command=command, sudo=sudo, timeout=timeout
        )

    def add_server(
        self,
        *,
        template_path: str,
        ip: str,
        port: int,
        root_user: str,
        root_password: str,
        extra_params: Optional[Dict[str, str]] = None,
    ) -> OperationResult[BundleData]:
        """Instantiate, validate, and persist a server from a catalog ID or template path."""

        return self._mutate(
            lambda: servers.add_server(
                self._state,
                self._resolve_server_template,
                template_path=template_path,
                ip=ip,
                port=port,
                root_user=root_user,
                root_password=root_password,
                extra_params=extra_params,
            )
        )

    def add_server_from_config(
        self,
        config: ServiceConfig,
        params: Dict[str, str],
    ) -> OperationResult[BundleData]:
        """Add a server from an already loaded configuration.

        This frontend integration helper preserves the same mutation boundary as
        :meth:`add_server`; SDK callers should normally use :meth:`add_server`.
        """

        return self._mutate(
            lambda: servers.add_server(
                self._state,
                lambda _: config,
                template_path=getattr(config, "path", config.id),
                ip=params.get("${MLOX_IP}", ""),
                port=int(params.get("${MLOX_PORT}", 0)),
                root_user=params.get("${MLOX_ROOT}", ""),
                root_password=params.get("${MLOX_ROOT_PW}", ""),
                extra_params=params,
            )
        )

    def setup_server(self, *, ip: str) -> OperationResult[ServerOperationData]:
        """Set up a registered server and persist its resulting state."""

        return self._mutate(lambda: servers.setup_server(self._state, ip=ip))

    def check_server_health(self, *, ip: str) -> OperationResult[ServerHealthData]:
        """Check a registered server's health and persist its normalized state."""

        bundle = self.infrastructure.get_bundle_by_ip(ip)
        if not bundle:
            return OperationResult(False, 5, "Server not found in infrastructure.")
        return self._mutate(
            lambda: servers.check_server_health(bundle.server),
        )

    def teardown_server(self, *, ip: str) -> OperationResult[None]:
        """Tear down a server and remove its bundle from the project.

        Removal is rejected when the bundle hosts the active secret manager.
        Remote teardown is best effort; a failed remote teardown is reported while
        the obsolete local bundle is still removed.
        """

        bundle = self.infrastructure.get_bundle_by_ip(ip)
        active_uuid = self.secret_manager_service_uuid
        if bundle and active_uuid and any(
            service.uuid == active_uuid for service in bundle.services
        ):
            return OperationResult(
                False,
                19,
                "Cannot remove the server hosting the active secret manager.",
            )
        return self._mutate(lambda: servers.teardown_server(self._state, ip=ip))

    def save_server_key(
        self, *, ip: str, output_path: str
    ) -> OperationResult[None]:
        """Export a server key to an encrypted file at ``output_path``."""

        return servers.save_server_key(
            self._state,
            save_to_json,
            self._repository.password,
            ip=ip,
            output_path=output_path,
        )

    def list_services(self) -> OperationResult[ListServicesData]:
        """List services across all project server bundles."""

        return services.list_services(self._state)

    def list_jitsi_organizers(self, *, name: str) -> OperationResult[dict[str, Any]]:
        return jitsi.organizer_operation(self._state, name=name, action="list")

    def add_jitsi_organizer(self, *, name: str, username: str, password: str) -> OperationResult[dict[str, Any]]:
        return jitsi.organizer_operation(self._state, name=name, action="add", username=username, password=password)

    def reset_jitsi_organizer_password(
        self, *, name: str, username: str, password: str
    ) -> OperationResult[dict[str, Any]]:
        return jitsi.organizer_operation(self._state, name=name, action="reset", username=username, password=password)

    def remove_jitsi_organizer(self, *, name: str, username: str) -> OperationResult[dict[str, Any]]:
        return jitsi.organizer_operation(self._state, name=name, action="remove", username=username)

    def apply_jitsi_organizer_access(
        self, *, name: str, public_url: str | None = None
    ) -> OperationResult[dict[str, Any]]:
        return self._mutate(lambda: jitsi.organizer_operation(
            self._state, name=name, action="apply", public_url=public_url))

    def list_proxy_routes(self, *, name: str) -> OperationResult[dict[str, Any]]:
        return docker_proxy.list_routes(self._state, name=name)

    def add_proxy_route(self, *, name: str, hostname: str, backend: str = "",
                        tls_mode: str = "self-signed", insecure_backend: bool = False,
                        backend_host: str = "", tls_secret_manager_uuid: str = "",
                        tls_secret_name: str = "", service_uuid: str = "") -> OperationResult[dict[str, Any]]:
        return self._mutate_proxy_routes(name, lambda: docker_proxy.add_route(
            self._state, name=name, hostname=hostname, backend=backend,
            tls_mode=tls_mode, insecure_backend=insecure_backend, backend_host=backend_host,
            tls_secret_manager_uuid=tls_secret_manager_uuid, tls_secret_name=tls_secret_name,
            service_uuid=service_uuid,
        ))

    def remove_proxy_route(self, *, name: str, hostname: str) -> OperationResult[dict[str, Any]]:
        return self._mutate_proxy_routes(name, lambda: docker_proxy.remove_route(self._state, name=name, hostname=hostname))

    def retry_proxy_certificate(self, *, name: str, hostname: str) -> OperationResult[dict[str, Any]]:
        return self._mutate_proxy_routes(name, lambda: docker_proxy.retry_certificate(
            self._state, name=name, hostname=hostname))

    def _mutate_proxy_routes(self, name: str, operation) -> OperationResult[dict[str, Any]]:
        from mlox.services.docker_proxy.docker import DockerProxyService

        service = self.infrastructure.get_service(name)
        bundle = self.infrastructure.get_bundle_by_service(service) if isinstance(service, DockerProxyService) else None
        previous = dict(service.routes) if isinstance(service, DockerProxyService) else None
        result = self._mutate(operation)
        if not result.success and previous is not None and service.routes != previous and bundle:
            try:
                with bundle.server.get_server_connection() as conn:
                    service._write_configuration(conn, previous)
                service.routes = previous
            except Exception as exc:
                return OperationResult(False, 1, f"{result.message} Proxy runtime rollback failed: {exc}. Reconcile the proxy before continuing.")
        return result

    def add_service(
        self,
        *,
        server_ip: str,
        template_id: str,
        params: Optional[Dict[str, str]] = None,
    ) -> OperationResult[ServiceData]:
        """Instantiate and persist a service on a registered server."""

        return self._mutate(
            lambda: services.add_service(
                self._state,
                load_service_config_by_id,
                server_ip=server_ip,
                template_id=template_id,
                params=params,
            )
        )

    def add_service_from_config(
        self,
        config: ServiceConfig,
        *,
        server_ip: str,
        params: Optional[Dict[str, str]] = None,
        service: AbstractService | None = None,
    ) -> OperationResult[ServiceData]:
        """Add a service from an already loaded configuration.

        This frontend integration helper supports pre-built service instances;
        SDK callers should normally use :meth:`add_service`.
        """

        return self._mutate(
            lambda: services.add_service(
                self._state,
                lambda _: config,
                server_ip=server_ip,
                template_id=config.id,
                params=params,
                service=service,
            )
        )

    def setup_service(self, *, name: str) -> OperationResult[ServiceData]:
        """Set up and start a registered service."""

        return self._mutate(lambda: services.setup_service(self._state, name=name))

    def check_service_health(self, *, name: str) -> OperationResult[ServiceHealthData]:
        """Check a service's health and persist its normalized state."""

        return self._mutate(
            lambda: services.check_service_health(self._state, name=name)
        )

    def teardown_service(self, *, name: str) -> OperationResult[ServiceData]:
        """Tear down and remove a service from the project.

        Removal is rejected when the service is the active secret manager.
        """

        service = self.infrastructure.get_service(name)
        if (
            service is not None
            and service.uuid == self.secret_manager_service_uuid
        ):
            return OperationResult(
                False,
                19,
                "Cannot remove the active secret manager. Select another one first.",
            )
        return self._mutate(lambda: services.teardown_service(self._state, name=name))

    def start_service(self, *, name: str) -> OperationResult[ServiceData]:
        """Start a previously configured service and persist its state."""

        return self._mutate(lambda: services.start_service(self._state, name=name))

    def restart_service(self, *, name: str) -> OperationResult[ServiceData]:
        """Restart or repair an initialized service and persist its state."""

        return self._mutate(lambda: services.restart_service(self._state, name=name))

    def bind_service_secret_manager(
        self, *, name: str, manager_uuid: str
    ) -> OperationResult[ServiceData]:
        """Bind a secret-manager provider and persist the service reference."""

        return self._mutate(
            lambda: services.bind_service_secret_manager(
                self._state,
                name=name,
                manager_uuid=manager_uuid,
            )
        )

    def unbind_service_secret_manager(
        self, *, name: str
    ) -> OperationResult[ServiceData]:
        """Remove a service's secret-manager binding and persist the change."""

        return self._mutate(
            lambda: services.unbind_service_secret_manager(self._state, name=name)
        )

    def bind_service_telemetry(
        self, *, name: str, telemetry_uuid: str
    ) -> OperationResult[ServiceData]:
        """Bind a telemetry provider and persist the service reference."""

        return self._mutate(
            lambda: services.bind_service_telemetry(
                self._state,
                name=name,
                telemetry_uuid=telemetry_uuid,
            )
        )

    def unbind_service_telemetry(
        self, *, name: str
    ) -> OperationResult[ServiceData]:
        """Remove a service's telemetry binding and persist the change."""

        return self._mutate(
            lambda: services.unbind_service_telemetry(self._state, name=name)
        )

    def stop_service(self, *, name: str) -> OperationResult[ServiceData]:
        """Stop an initialized service and persist its state."""

        return self._mutate(lambda: services.stop_service(self._state, name=name))

    def rename_service(
        self, *, name: str, new_name: str
    ) -> OperationResult[ServiceData]:
        """Rename a service while preserving its stable UUID."""

        return self._mutate(
            lambda: services.rename_service(
                self._state,
                name=name,
                new_name=new_name,
            )
        )

    def service_logs(
        self,
        *,
        name: str,
        label: Optional[str] = None,
        tail: int = 200,
    ) -> OperationResult[ServiceLogsData]:
        """Return recent logs for a service or one of its log labels."""

        return services.service_logs(
            self._state,
            name=name,
            label=label,
            tail=tail,
        )

    def list_models(
        self,
        *,
        registry_name: Optional[str] = None,
    ) -> OperationResult[ListModelsData]:
        """List models, optionally restricted to one registry service."""

        return models.list_models(self._state, registry_name=registry_name)

    def deploy_model(
        self,
        *,
        registry_name: Optional[str],
        model_name: str,
        model_version: str,
        server_ip: str,
        template_id: str = DEFAULT_MLSERVER_TEMPLATE_ID,
    ) -> OperationResult[ServiceData]:
        """Deploy a registered model as a model-serving service."""

        return self._mutate(
            lambda: models.deploy_model(
                self._state,
                lambda current_project, **kwargs: services.add_service(
                    current_project,
                    load_service_config_by_id,
                    **kwargs,
                ),
                services.setup_service,
                registry_name=registry_name,
                model_name=model_name,
                model_version=model_version,
                server_ip=server_ip,
                template_id=template_id,
            )
        )

    @staticmethod
    def list_server_configs(substrings: list[str] | None = None) -> OperationResult[ListConfigsData]:
        """List available server configuration templates."""

        return servers.list_server_configs(load_all_server_configs, substrings)

    @staticmethod
    def list_service_configs(substrings: list[str] | None = None) -> OperationResult[ListConfigsData]:
        """List available service configuration templates."""

        return services.list_service_configs(load_all_service_configs, substrings)
