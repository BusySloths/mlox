"""Server selection exercises the real catalog and encrypted persistence boundary."""

from copy import deepcopy
from importlib import metadata
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from mlox import cli
from mlox.application.result import OperationResult
from mlox.config import get_stacks_path, load_all_server_configs
from mlox.project import ProjectWorkspace
from mlox.servers.connector.virtual import VirtualConnectorServer
from mlox.servers.ubuntu.native import UbuntuNativeServer


@pytest.fixture
def workspace(tmp_path):
    return ProjectWorkspace.create(str(tmp_path / "project"), "pw")


def add(workspace, template):
    return workspace.add_server(
        template_path=template, ip="connector.example", port=22,
        root_user="root", root_password="pw",
    )


def test_builtin_id_persists_once_and_reloads(workspace, monkeypatch):
    commit = Mock(wraps=workspace.commit)
    monkeypatch.setattr(workspace, "commit", commit)
    result = add(workspace, "connector-server")
    assert result.success, result.message
    commit.assert_called_once_with()
    workspace.reload()
    assert len(workspace.infrastructure.bundles) == 1
    assert isinstance(workspace.infrastructure.bundles[0].server, VirtualConnectorServer)
    assert workspace.infrastructure.bundles[0].server.service_config_id == "connector-server"


@pytest.mark.parametrize("template", ["unknown", "postgres-16-bullseye-docker", "missing.yaml", "/missing/server.yaml"])
def test_failed_resolution_never_commits_and_rolls_back(workspace, monkeypatch, template):
    commit = Mock()
    monkeypatch.setattr(workspace, "commit", commit)
    workspace.descr = "uncommitted"
    result = add(workspace, template)
    assert (result.success, result.code, result.message) == (False, 3, "Server template not found.")
    commit.assert_not_called()
    assert workspace.descr != "uncommitted"
    assert workspace.infrastructure.bundles == []


@pytest.mark.parametrize("path", ["", "external/nonexistent.yaml"])
@pytest.mark.parametrize("config_id", ["plugin-server", "ubuntu.docker"])
def test_entrypoint_object_used_directly_with_id_precedence(workspace, monkeypatch, path, config_id):
    config = deepcopy(next(c for c in load_all_server_configs() if c.id == "connector-server"))
    config.id = config_id
    config.path = path
    entry = SimpleNamespace(load=lambda: lambda: config)
    monkeypatch.setattr(metadata, "entry_points", lambda: SimpleNamespace(
        select=lambda *, group: [entry] if group == "mlox.server_plugins" else []
    ))
    instantiate = Mock(wraps=config.instantiate_server)
    monkeypatch.setattr(config, "instantiate_server", instantiate)
    result = add(workspace, config_id)
    assert result.success, result.message
    instantiate.assert_called_once()
    assert workspace.infrastructure.configs[config_id] is config
    workspace.reload()
    assert isinstance(workspace.infrastructure.bundles[0].server, VirtualConnectorServer)
    assert workspace.infrastructure.bundles[0].server.service_config_id == config_id


@pytest.mark.parametrize("kind", ["bundled", "absolute", "relative"])
def test_file_path_compatibility(workspace, tmp_path, monkeypatch, kind):
    from pathlib import Path
    source = Path(get_stacks_path("mlox-server")) / "connector/mlox-server.connector.yaml"
    if kind == "bundled":
        template = "connector/mlox-server.connector.yaml"
    else:
        target = tmp_path / "custom.yaml"
        target.write_text(source.read_text())
        monkeypatch.chdir(tmp_path)
        template = str(target) if kind == "absolute" else "custom.yaml"
    result = add(workspace, template)
    assert result.success, result.message
    workspace.reload()
    assert workspace.infrastructure.bundles[0].server.service_config_id == "connector-server"


@pytest.mark.parametrize("template", ["ubuntu.docker", "ubuntu/mlox-server.ubuntu.docker.yaml", "ubuntu-docker-24.04-server"])
def test_ubuntu_compatibility_without_network(workspace, monkeypatch, template):
    connection = Mock(return_value=True)
    monkeypatch.setattr(UbuntuNativeServer, "test_connection", connection)
    result = add(workspace, template)
    assert result.success, result.message
    connection.assert_called_once_with()


def test_failed_connection_rolls_back(workspace, monkeypatch):
    monkeypatch.setattr(VirtualConnectorServer, "test_connection", lambda self: False)
    commit = Mock()
    monkeypatch.setattr(workspace, "commit", commit)
    result = add(workspace, "connector-server")
    assert not result.success
    commit.assert_not_called()
    assert workspace.infrastructure.bundles == []


@pytest.mark.parametrize("template", ["connector-server", "plugin-server", "ubuntu.docker", "./server.yaml"])
def test_cli_passes_template_unchanged(monkeypatch, template):
    operation = Mock(return_value=OperationResult(True, 0, "Added."))
    monkeypatch.setattr(ProjectWorkspace, "open", lambda *args: SimpleNamespace(add_server=operation))
    result = CliRunner().invoke(cli.app, [
        "server", "add", "--project", "project", "--password", "pw",
        "--server-template", template, "--ip", "connector.example", "--root-pw", "pw",
    ])
    assert result.exit_code == 0, result.output
    assert operation.call_args.kwargs["template_path"] == template


def test_tui_loaded_config_bypasses_resolution(workspace, monkeypatch):
    config = next(c for c in load_all_server_configs() if c.id == "connector-server")
    config.path = ""
    resolver = Mock(side_effect=AssertionError("TUI must use its loaded config"))
    monkeypatch.setattr(workspace, "_resolve_server_template", resolver)
    result = workspace.add_server_from_config(config, {"${MLOX_IP}": "tui-connectors"})
    assert result.success, result.message
    resolver.assert_not_called()
    workspace.reload()
    assert workspace.infrastructure.bundles[0].server.ip == "tui-connectors"


@pytest.mark.parametrize("template", ["connector-server", "ubuntu-docker-24.04-server"])
def test_builtin_catalog_ids_bypass_file_and_shorthand_resolution(workspace, monkeypatch, template):
    file_loader = Mock(side_effect=AssertionError("Exact catalog IDs must not load a path"))
    monkeypatch.setattr("mlox.project.workspace.load_config", file_loader)
    monkeypatch.setattr(UbuntuNativeServer, "test_connection", lambda self: True)
    result = add(workspace, template)
    assert result.success, result.message
    assert result.data["bundle"].server.service_config_id == template
    file_loader.assert_not_called()
