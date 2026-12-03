from contextlib import nullcontext
import shlex
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from mlox.application.use_cases.updates import server_updates
from mlox.config import load_all_server_configs, _load_build_class
from mlox.contracts.servers import (
    AbstractSystemUpdatableServer, AbstractBackendUpdatableServer, ServerCapability, supported_update_scopes,
)
from mlox.servers.ubuntu.docker import UbuntuDockerServer
from mlox.servers.ubuntu.k3s import UbuntuK3sServer
from mlox.servers.ubuntu.native import UbuntuNativeServer
from mlox.servers.ubuntu.simple import UbuntuSimpleServer
from mlox.servers.ubuntu.updates import DOCKER_PACKAGES, parse_updates

LISTING = """Listing...
openssl/noble-updates 3.0.14 amd64 [upgradable from: 3.0.13]
docker-ce/stable 5:29.1 amd64 [upgradable from: 5:28.0]
held-lib/noble 2 amd64 [upgradable from: 1]
"""


def make_server(cls=UbuntuDockerServer, *, fail=None, simulation="Inst docker-ce [5:28.0] (5:29.1 stable [amd64])\n"):
    server = cls(ip="host", root="root", root_pw="pw", service_config_id="cfg")
    commands = []

    def sudo(command, **kwargs):
        command = shlex.split(command)[2]
        commands.append(command)
        output = ""
        if "apt list" in command:
            output = LISTING
        elif "showhold" in command:
            output = "held-lib\n"
        elif "--simulate" in command:
            output = simulation
        elif "reboot-required" in command:
            output = "yes\n"
        return SimpleNamespace(exited=1 if fail and fail in command else 0,
                               stdout=output, stderr="test error" if fail and fail in command else "")

    server.get_server_connection = lambda: nullcontext(SimpleNamespace(sudo=sudo))
    return server, commands


def test_catalog_advertises_only_concrete_update_capabilities():
    for config in load_all_server_configs(include_plugins=False):
        cls = _load_build_class(config)
        for capability, contract, advertised in (
            (ServerCapability.SYSTEM_UPDATABLE, AbstractSystemUpdatableServer, config.server_capabilities()),
            (ServerCapability.BACKEND_UPDATABLE, AbstractBackendUpdatableServer, config.backend_capabilities()),
        ):
            if capability in advertised:
                assert issubclass(cls, contract)
                assert capability in cls.capabilities
                assert not cls.__abstractmethods__
    assert supported_update_scopes(make_server(UbuntuSimpleServer)[0]) == ()


@pytest.mark.parametrize("cls,scopes", [
    (UbuntuNativeServer, ("system",)),
    (UbuntuDockerServer, ("system", "backend")),
    (UbuntuK3sServer, ("system",)),
    (UbuntuSimpleServer, ()),
])
def test_update_scope_support_matches_capabilities_and_reports(cls, scopes):
    server, _ = make_server(cls)
    assert supported_update_scopes(server) == scopes
    if scopes:
        report = server.check_updates()
        assert report.system_supported == ("system" in scopes)
        assert report.backend_supported == ("backend" in scopes)


@pytest.mark.parametrize("cls", [UbuntuNativeServer, UbuntuK3sServer, UbuntuSimpleServer])
@pytest.mark.parametrize("scope", ["backend", "all"])
def test_unsupported_update_scope_rejected_before_connection(cls, scope):
    server, commands = make_server(cls)
    with pytest.raises(ValueError):
        server.apply_updates(scope=scope)
    assert commands == []
    server.apply_updates = Mock()
    project = SimpleNamespace(infrastructure=SimpleNamespace(get_bundle_by_ip=lambda ip: SimpleNamespace(server=server)))
    result = server_updates(project, ip="host", apply=True, scope=scope)
    assert not result.success and result.code == 13
    server.apply_updates.assert_not_called()


def test_unimplemented_or_unadvertised_update_contracts_are_not_supported():
    assert supported_update_scopes(SimpleNamespace(capabilities={ServerCapability.SYSTEM_UPDATABLE})) == ()
    server, _ = make_server()
    server.capabilities = {ServerCapability.BACKEND_UPDATABLE}
    assert supported_update_scopes(server) == ("backend",)
    project = SimpleNamespace(infrastructure=SimpleNamespace(get_bundle_by_ip=lambda ip: SimpleNamespace(server=server)))
    server.apply_updates = Mock()
    assert server_updates(project, ip="host", apply=True, scope="system").code == 13
    server.apply_updates.assert_not_called()


def test_check_reports_separate_candidates_holds_reboot_and_fixes_without_installing():
    server, commands = make_server()
    report = server.check_updates()
    assert [(p.name, p.scope, p.held) for p in report.packages] == [
        ("openssl", "system", False), ("docker-ce", "backend", False), ("held-lib", "system", True),
    ]
    assert report.checked_at and report.reboot_required
    assert report.fixes[0].phase == "before"
    assert not any(" install " in c or "systemctl" in c for c in commands)


def test_package_parser_handles_multiarch_and_rejects_malformed_candidates():
    result = parse_updates("libssl3:arm64/noble 3.1 arm64 [upgradable from: 3.0]", {"libssl3"}, DOCKER_PACKAGES)
    assert result[0].name == "libssl3:arm64" and result[0].held
    with pytest.raises(RuntimeError, match="Unrecognized"):
        parse_updates("broken [upgradable from: 1]", set(), DOCKER_PACKAGES)


def test_backend_apply_pins_version_and_runs_required_fixes_in_order():
    server, commands = make_server()
    report = server.apply_updates(scope="backend", packages=["docker-ce"])
    assert report.applied == ["docker-ce"]
    install = next(i for i, c in enumerate(commands) if "apt-get -y" in c and " install " in c)
    assert "docker-ce=5:29.1" in commands[install]
    assert "--no-remove --only-upgrade" in commands[install]
    assert "openssl=" not in commands[install]
    assert next(i for i, c in enumerate(commands) if "mlox-api-compatibility.conf" in c) < install
    assert commands.index("systemctl is-active --quiet docker") > install
    assert "override.conf" not in " ".join(commands)


def test_system_apply_excludes_backend_and_held_packages():
    server, commands = make_server(simulation="Inst openssl [3.0.13] (3.0.14 noble [amd64])\n")
    report = server.apply_updates()
    assert report.applied == ["openssl"]
    install = next(c for c in commands if "apt-get -y" in c and " install " in c)
    assert "openssl=3.0.14" in install and "docker-ce=" not in install and "held-lib=" not in install
    assert not any("systemctl" in c for c in commands)


@pytest.mark.parametrize("scope,packages", [
    ("oops", None), ("system", ["openssl; reboot"]), ("system", ["-y"]),
    ("system", ["docker-ce"]), ("system", ["held-lib"]), ("system", ["unknown"]),
])
def test_invalid_or_held_selections_never_install(scope, packages):
    server, commands = make_server()
    with pytest.raises(ValueError):
        server.apply_updates(scope=scope, packages=packages)
    assert not any("apt-get -y" in c for c in commands)


@pytest.mark.parametrize("simulation", [
    "Inst docker-ce [28] (29 stable [amd64])\n", "Remv openssl [3.0.13]\n",
])
def test_cross_scope_or_removing_plan_is_rejected(simulation):
    server, commands = make_server(simulation=simulation)
    with pytest.raises((ValueError, RuntimeError)):
        server.apply_updates(scope="system")
    assert not any("apt-get -y" in c for c in commands)


@pytest.mark.parametrize("failure", ["apt-get -o", "apt list", "--simulate", "daemon-reload", "apt-get -y", "is-active"])
def test_required_failures_are_reported_and_do_not_claim_success(failure):
    server, commands = make_server(fail=failure)
    project = SimpleNamespace(infrastructure=SimpleNamespace(get_bundle_by_ip=lambda ip: SimpleNamespace(server=server)))
    result = server_updates(project, ip="host", apply=True, scope="backend")
    assert not result.success and result.code == 12
    assert "partially applied" in result.message
    if failure in {"apt-get -o", "apt list", "--simulate", "daemon-reload"}:
        assert not any("apt-get -y" in c for c in commands)


def test_k3s_does_not_claim_runtime_is_current_or_run_docker_fixes():
    server, commands = make_server(UbuntuK3sServer)
    report = server.check_updates()
    assert not report.backend_supported and "K3s" in report.backend_note
    assert not report.fixes
    with pytest.raises(ValueError, match="coordinated"):
        server.apply_updates(scope="backend")


def test_missing_or_unadvertised_servers_rejected():
    infra = SimpleNamespace(get_bundle_by_ip=lambda ip: None)
    assert server_updates(SimpleNamespace(infrastructure=infra), ip="missing").code == 5
    server, _ = make_server(UbuntuSimpleServer)
    infra.get_bundle_by_ip = lambda ip: SimpleNamespace(server=server)
    assert server_updates(SimpleNamespace(infrastructure=infra), ip="host").code == 13


def test_cli_exposes_check_scope_and_repeatable_packages(monkeypatch):
    from mlox.cli.app import app
    from mlox.project import ProjectWorkspace
    from mlox.application.result import OperationResult
    workspace = Mock()
    workspace.check_server_updates.return_value = OperationResult(True, 0, "Checked.", {"packages": [], "fixes": []})
    workspace.apply_server_updates.return_value = workspace.check_server_updates.return_value
    monkeypatch.setattr(ProjectWorkspace, "open", Mock(return_value=workspace))
    runner = CliRunner()
    result = runner.invoke(app, ["server", "update", "--help"])
    assert result.exit_code == 0, result.output
    assert "--scope" in result.output and "--package" in result.output

    result = runner.invoke(app, ["server", "update", "host", "--project", "p", "--password", "pw",
                                 "--scope", "backend", "--package", "docker-ce", "--package", "containerd.io"])
    assert result.exit_code == 0, result.output
    workspace.apply_server_updates.assert_called_once_with(
        ip="host", scope="backend", packages=["docker-ce", "containerd.io"],
    )
    result = runner.invoke(app, [
        "--output", "json", "server", "update-check", "host", "--project", "p", "--password", "pw",
    ])
    assert result.exit_code == 0, result.output
    workspace.check_server_updates.assert_called_once_with(ip="host")


def test_system_providers_can_register_package_specific_fixes():
    from mlox.contracts.servers import UpdateFix
    server, _ = make_server(UbuntuNativeServer, simulation="Inst openssl [1] (2 noble [amd64])\n")
    before, after = Mock(), Mock()
    server.prepare_openssl = before
    server.verify_openssl = after
    server.update_fixes = lambda: [
        UpdateFix("openssl-prepare", "Prepare OpenSSL config", "before", "prepare_openssl", ("openssl",)),
        UpdateFix("openssl-verify", "Verify OpenSSL config", "after", "verify_openssl", ("openssl",)),
    ]
    report = server.apply_updates(packages=["openssl"])
    assert report.applied == ["openssl"]
    before.assert_called_once()
    after.assert_called_once()


@pytest.mark.parametrize("cls,options", [
    (UbuntuNativeServer, [("System", "system")]),
    (UbuntuK3sServer, [("System", "system")]),
    (UbuntuDockerServer, [("System", "system"), ("Backend", "backend"), ("Both", "all")]),
    (UbuntuSimpleServer, []),
])
def test_tui_scope_selector_only_offers_supported_updates(cls, options):
    pytest.importorskip("textual")
    from textual.widgets import Select
    from mlox.tui.screens.dashboard.updates_panel import UpdatesPanel

    server, _ = make_server(cls)
    widgets = {
        "#update-server": SimpleNamespace(value="selected"),
        "#update-scope": SimpleNamespace(set_options=Mock(), value=None, disabled=False),
        "#update-apply": SimpleNamespace(disabled=False),
        "#update-results": SimpleNamespace(clear=Mock()),
        "#update-status": SimpleNamespace(update=Mock()),
    }
    panel = SimpleNamespace(_servers={"selected": server}, _checked_server="previous",
                            query_one=lambda selector, kind: widgets[selector])
    UpdatesPanel.server_changed(panel)
    widgets["#update-scope"].set_options.assert_called_once_with(options)
    assert widgets["#update-scope"].value == ("system" if options else Select.BLANK)
    assert widgets["#update-scope"].disabled == (not bool(options))
    assert widgets["#update-apply"].disabled and panel._checked_server is None
