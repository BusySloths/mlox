"""APT maintenance for managed Ubuntu servers, independent of provisioning."""

from datetime import datetime, timezone
import re
import shlex

from mlox.contracts.servers.updates import PackageUpdate, UpdateFix, UpdateReport, supported_update_scopes

DOCKER_PACKAGES = frozenset({
    "docker-ce", "docker-ce-cli", "docker-ce-rootless-extras", "containerd.io",
    "docker-buildx-plugin", "docker-compose-plugin", "docker.io", "containerd", "runc",
})
PACKAGE_NAME = re.compile(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9]+)?\Z")


def run_required(conn, command: str, *, timeout: int = 300) -> str:
    result = conn.sudo(
        "sh -c " + shlex.quote(command), hide=True, warn=True, pty=False, in_stream=False, timeout=timeout,
    )
    if result.exited:
        raise RuntimeError(f"Package maintenance failed (exit {result.exited}): {result.stderr.strip()}")
    return result.stdout


def parse_updates(output: str, held: set[str], backend_packages: frozenset[str]) -> list[PackageUpdate]:
    updates = []
    for line in output.splitlines():
        match = re.match(r"^(\S+?)/\S+\s+(\S+)\s+\S+\s+\[upgradable from: (.+?)\]$", line.strip())
        if not match:
            if "[upgradable from:" in line:
                raise RuntimeError(f"Unrecognized APT candidate row: {line}")
            continue
        name, candidate, installed = match.groups()
        base = name.split(":")[0]
        updates.append(PackageUpdate(name, installed, candidate,
                                     "backend" if base in backend_packages else "system",
                                     name in held or base in held))
    return updates


class UbuntuUpdatesMixin:
    def update_backend_packages(self) -> frozenset[str]:
        return frozenset()

    def update_backend_note(self) -> str:
        return ""

    def update_fixes(self) -> list[UpdateFix]:
        return []

    def _check_updates(self, conn, *, refresh: bool = True) -> UpdateReport:
        if refresh:
            run_required(conn, "env LC_ALL=C apt-get -o DPkg::Lock::Timeout=300 -o APT::Update::Error-Mode=any update")
        held = set(run_required(conn, "env LC_ALL=C apt-mark showhold").split())
        output = run_required(conn, "env LC_ALL=C apt list --upgradable 2>/dev/null")
        reboot = run_required(conn, "if test -f /var/run/reboot-required; then echo yes; fi")
        scopes = supported_update_scopes(self)
        note = self.update_backend_note()
        return UpdateReport(
            packages=[package for package in parse_updates(output, held, self.update_backend_packages())
                      if package.scope in scopes],
            checked_at=datetime.now(timezone.utc).isoformat(), reboot_required=reboot.strip() == "yes",
            system_supported="system" in scopes, backend_supported="backend" in scopes,
            backend_note=note, fixes=self.update_fixes(),
        )

    def check_updates(self) -> UpdateReport:
        if not supported_update_scopes(self):
            raise ValueError("Server does not support package updates.")
        with self.get_server_connection() as conn:
            return self._check_updates(conn)

    def apply_updates(self, *, scope: str = "system", packages: list[str] | None = None) -> UpdateReport:
        if scope not in {"system", "backend", "all"}:
            raise ValueError("Update scope must be system, backend, or all.")
        if packages is not None and (not packages or any(not PACKAGE_NAME.fullmatch(p) for p in packages)):
            raise ValueError("Select valid installed package names, without versions or shell syntax.")
        supported = set(supported_update_scopes(self))
        requested = {"system", "backend"} if scope == "all" else {scope}
        missing = requested - supported
        if missing:
            note = self.update_backend_note() if "backend" in missing else ""
            raise ValueError(note or f"Server does not support {', '.join(sorted(missing))} updates.")
        with self.get_server_connection() as conn:
            report = self._check_updates(conn)
            eligible = {p.name: p for p in report.packages if scope == "all" or p.scope == scope}
            if packages is not None:
                missing = set(packages) - eligible.keys()
                if missing:
                    raise ValueError(f"Packages have no update in the selected scope: {', '.join(sorted(missing))}")
                eligible = {name: eligible[name] for name in dict.fromkeys(packages)}
                if any(p.held for p in eligible.values()):
                    raise ValueError("Selected packages are held; package holds are never overridden.")
            chosen = [p for p in eligible.values() if not p.held]
            if not chosen:
                return report
            targets = " ".join(shlex.quote(f"{p.name}={p.candidate}") for p in chosen)
            command = (
                "env LC_ALL=C DEBIAN_FRONTEND=noninteractive apt-get -y "
                "-o DPkg::Lock::Timeout=300 --no-remove --only-upgrade install " + targets
            )
            simulation = run_required(conn, command.replace("apt-get -y", "apt-get --simulate"))
            changed = re.findall(r"^Inst (\S+)", simulation, re.MULTILINE)
            if re.search(r"^Remv ", simulation, re.MULTILINE):
                raise RuntimeError("Update would remove packages; refusing transaction.")
            backend_packages = self.update_backend_packages()
            for name in changed:
                package_scope = "backend" if name.split(":")[0] in backend_packages else "system"
                if scope != "all" and package_scope != scope:
                    raise ValueError(
                        "Dependencies cross the selected scope; use scope all to include "
                        "both system and backend packages."
                    )
                if name in {p.name for p in report.packages if p.held}:
                    raise ValueError("Update would change a held package.")
            if not changed:
                return report
            changed_names = {n.split(":")[0] for n in changed}
            fixes = [fix for fix in self.update_fixes()
                     if not fix.packages or changed_names.intersection(fix.packages)]
            for fix in fixes:
                if fix.phase == "before":
                    getattr(self, fix.method)(conn)
            run_required(conn, command, timeout=1800)
            for fix in fixes:
                if fix.phase == "after":
                    getattr(self, fix.method)(conn)
            remaining = self._check_updates(conn, refresh=False)
            remaining.applied = changed
            return remaining
