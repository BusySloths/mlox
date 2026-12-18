"""Template selectors share AND filtering and preserve exact-match precedence."""
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mlox import cli, config
from mlox.project import ProjectWorkspace


def catalog():
    return [SimpleNamespace(id=value, path="external/path.yaml") for value in
            ["app-docker", "app-docker-extra", "app-native"]]


def test_service_resolution(monkeypatch):
    monkeypatch.setattr(config, "load_all_service_configs",
                        lambda prefix: catalog() if prefix == "mlox" else [])
    assert config.load_service_config_by_id("app-docker").id == "app-docker"
    assert config.load_service_config_by_id("APP EXTRA").id == "app-docker-extra"
    assert config.load_service_config_by_id("external") is None
    assert config.load_service_config_by_id("") is None
    with pytest.raises(config.AmbiguousTemplateError, match="app-docker, app-docker-extra"):
        config.load_service_config_by_id("docker")


def test_server_resolution(monkeypatch):
    monkeypatch.setattr("mlox.project.workspace.load_all_server_configs", catalog)
    assert ProjectWorkspace._resolve_server_template("APP EXTRA").id == "app-docker-extra"
    assert ProjectWorkspace._resolve_server_template("app-docker").id == "app-docker"
    with pytest.raises(config.AmbiguousTemplateError):
        ProjectWorkspace._resolve_server_template("docker")


@pytest.mark.parametrize("kind", ["server", "service"])
@pytest.mark.parametrize("command", [["templates"], ["configs", "list"]])
def test_cli_filters_without_project(monkeypatch, kind, command):
    monkeypatch.setattr(f"mlox.project.workspace.load_all_{kind}_configs", catalog)
    result = CliRunner().invoke(cli.app, ["--output", "json", kind, *command, "APP", "EXTRA"])
    assert result.exit_code == 0, result.output
    import json
    assert [row["id"] for row in json.loads(result.output)["data"]["configs"]] == ["app-docker-extra"]


@pytest.mark.parametrize("kind", ["server", "service"])
def test_ambiguous_add_returns_failure_before_mutation(kind):
    from mlox.application.use_cases import servers, services

    def ambiguous(_):
        raise config.AmbiguousTemplateError("Multiple templates match: a, b")

    if kind == "server":
        result = servers.add_server(None, ambiguous, template_path="a", ip="x", port=22,
                                    root_user="root", root_password="pw")
    else:
        result = services.add_service(None, ambiguous, template_id="a", server_ip="x")
    assert not result.success
    assert result.message == "Multiple templates match: a, b"
