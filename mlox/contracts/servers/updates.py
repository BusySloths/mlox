"""Optional package maintenance contract; release migrations are separate."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class PackageUpdate:
    name: str
    installed: str
    candidate: str
    scope: str
    held: bool = False


@dataclass(frozen=True)
class UpdateFix:
    """Code-owned, idempotent compatibility step around a package transaction."""

    id: str
    description: str
    phase: str
    method: str
    packages: tuple[str, ...] = ()


@dataclass
class UpdateReport:
    packages: list[PackageUpdate] = field(default_factory=list)
    checked_at: str = ""
    reboot_required: bool = False
    system_supported: bool = False
    backend_supported: bool = False
    backend_note: str = ""
    fixes: list[UpdateFix] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)


class AbstractUpdatableServer(ABC):
    @abstractmethod
    def check_updates(self) -> UpdateReport:
        """Refresh repository metadata and report system and backend candidates."""

    @abstractmethod
    def apply_updates(self, *, scope: str = "system", packages: list[str] | None = None) -> UpdateReport:
        """Apply selected updates, respecting holds and reporting remaining updates."""


class AbstractSystemUpdatableServer(AbstractUpdatableServer):
    """Optional maintenance of the server's operating-system packages."""


class AbstractBackendUpdatableServer(AbstractUpdatableServer):
    """Optional maintenance of the server's backend runtime packages."""


def supported_update_scopes(server: object) -> tuple[str, ...]:
    """Require both an advertised capability and its implementation contract."""
    from .capabilities import ServerCapability

    capabilities = getattr(server, "capabilities", ())
    return tuple(scope for scope, capability, contract in (
        ("system", ServerCapability.SYSTEM_UPDATABLE, AbstractSystemUpdatableServer),
        ("backend", ServerCapability.BACKEND_UPDATABLE, AbstractBackendUpdatableServer),
    ) if capability in capabilities and isinstance(server, contract))
