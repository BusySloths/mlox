import pytest
import os
import json
from types import SimpleNamespace
from unittest import mock

from typer.testing import CliRunner

from mlox import cli
from mlox.project import ProjectWorkspace
from mlox.application.result import OperationResult

typer = pytest.importorskip("typer")
runner = CliRunner()


def test_schema_describes_nested_commands():
    result = runner.invoke(cli.app, ["schema"])
    assert result.exit_code == 0
    schema = json.loads(result.stdout)
    service = next(c for c in schema["cli"]["commands"] if c["path"][-1] == "service")
    setup = next(c for c in service["commands"] if c["path"][-1] == "setup")
    assert any(p["name"] == "name" and p["required"] for p in setup["parameters"])


def test_firewall_access_cli_passes_duration_and_reports_partial_failure(monkeypatch):
    result_data = {"servers": [{"server": "one", "status": "added"}, {"server": "two", "status": "failed"}]}
    operation = _patch_application(monkeypatch, "grant_firewall_access", OperationResult(False, 4, "partial", result_data))
    result = runner.invoke(cli.app, ["--output", "json", "firewall", "access-add", "--project", "p", "--password", "pw", "--duration", "1h"])
    assert result.exit_code == 4
    assert json.loads(result.stdout)["data"] == result_data
    operation.assert_called_once_with(duration="1h")


def test_json_argument_errors_and_dotenv_project_selection(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MLOX_PROJECT_PATH", "temporary")
    monkeypatch.setenv("MLOX_PROJECT_PASSWORD", "temporary")
    monkeypatch.delenv("MLOX_PROJECT_PATH", raising=False)
    monkeypatch.delenv("MLOX_PROJECT_PASSWORD", raising=False)
    (tmp_path / ".env").write_text("MLOX_PROJECT_PATH=example.mlox\nMLOX_PROJECT_PASSWORD=pw\n")
    operation = _patch_application(monkeypatch, "service_logs", OperationResult(True, 0, "ok", {"logs": "test"}))
    result = runner.invoke(cli.app, ["--output", "json", "service", "logs", "collector", "--tail", "5"])
    assert result.exit_code == 0
    operation.assert_called_once_with(name="collector", label=None, tail=5)
    ProjectWorkspace.open.assert_called_once_with("example.mlox", "pw")
    result = runner.invoke(cli.app, ["--output", "json", "server", "exec", "--ip", "host"])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == "invalid_arguments"


def test_service_inspection_by_uuid_and_ambiguous_name():
    workspace = ProjectWorkspace.__new__(ProjectWorkspace)
    workspace.list_services = mock.Mock(return_value=OperationResult(True, 0, "ok", {"services": [
        {"uuid": "one", "name": "collector"}, {"uuid": "two", "name": "collector"},
    ]}))
    assert workspace.inspect_service(identifier="one").data["service"]["uuid"] == "one"
    assert not workspace.inspect_service(identifier="collector").success


def test_server_inspection_shows_ssh_username_in_both_output_modes(monkeypatch):
    server = SimpleNamespace(
        ip="192.0.2.42", uuid="server-1", capabilities={"terminal"},
        root="root", mlox_user=SimpleNamespace(name="mlox_abc"),
    )
    bundle = SimpleNamespace(name="work", server=server, services=[])
    infrastructure = SimpleNamespace(bundles=[bundle], get_bundle_by_ip=lambda ip: bundle)
    workspace = ProjectWorkspace.__new__(ProjectWorkspace)
    workspace._state = SimpleNamespace(infrastructure=infrastructure)
    monkeypatch.setattr(ProjectWorkspace, "open", mock.Mock(return_value=workspace))

    for prefix in ([], ["--output", "json"]):
        result = runner.invoke(cli.app, [*prefix, "server", "inspect", "work", "--project", "proj", "--password", "pw"])
        assert result.exit_code == 0
        data = json.loads(result.stdout)
        if prefix:
            data = data["data"]
        assert data["server"]["ssh_username"] == "mlox_abc"


def test_json_output_handles_success_failure_and_domain_objects(monkeypatch):
    service = SimpleNamespace(name="collector", uuid="abc", state="running", token="secret")
    _patch_application(monkeypatch, "setup_service", OperationResult(True, 0, "ok", {"service": service}))
    result = runner.invoke(cli.app, ["--output", "json", "service", "setup", "--project", "proj", "collector", "--password", "pw"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["data"]["service"] == {"name": "collector", "uuid": "abc", "state": "running"}
    assert "secret" not in result.stdout

    _patch_application(monkeypatch, "setup_service", OperationResult(False, 7, "failed"))
    result = runner.invoke(cli.app, ["--output", "json", "service", "setup", "--project", "proj", "collector", "--password", "pw"])
    assert result.exit_code == 7
    assert json.loads(result.stdout)["success"] is False


def _patch_application(monkeypatch, method_name, result):
    method = mock.Mock(return_value=result)
    application = SimpleNamespace(**{method_name: method})
    monkeypatch.setattr(ProjectWorkspace, "open", mock.Mock(return_value=application))
    return method


def test_parse_kv_parses_pairs():
    data = ["FOO=bar", "BAZ=qux", "invalid", "COMPLEX=value=with=equals"]
    result = cli.parse_kv(data)

    assert result == {
        "FOO": "bar",
        "BAZ": "qux",
        "COMPLEX": "value=with=equals",
    }


def test_handle_result_success():
    result = OperationResult(True, 0, "ok")

    assert cli._handle_result(result) is result


def test_handle_result_failure(capsys):
    result = OperationResult(False, 3, "boom")

    with pytest.raises(typer.Exit) as exc_info:
        cli._handle_result(result)

    assert exc_info.value.exit_code == 3
    captured = capsys.readouterr()
    assert "boom" in captured.err


def test_server_list_no_servers(monkeypatch):
    operation_result = OperationResult(True, 0, "No servers found.", {"servers": []})
    _patch_application(monkeypatch, "list_servers", operation_result)

    result = runner.invoke(cli.app, ["server", "list", "--project", "proj", "--password", "pw"])

    assert result.exit_code == 0
    assert "No servers found." in result.stdout


def test_server_list_outputs_servers(monkeypatch):
    payload = {"servers": [{"ip": "1.1.1.1", "bundle_name": "work-server", "state": "running", "service_count": 3}]}
    operation_result = OperationResult(
        True, 0, "Servers retrieved successfully.", payload
    )
    mock_list = mock.Mock(return_value=operation_result)
    application = SimpleNamespace(list_servers=mock_list)
    monkeypatch.setattr(ProjectWorkspace, "open", mock.Mock(return_value=application))

    result = runner.invoke(cli.app, ["server", "list", "--project", "proj", "--password", "pw"])

    assert result.exit_code == 0
    assert "Servers" in result.stdout
    assert "| IP" in result.stdout
    assert "| 1.1.1.1" in result.stdout
    assert "Bundle" in result.stdout
    assert "work-server" in result.stdout
    assert "running" in result.stdout
    mock_list.assert_called_once_with()


def test_server_add_failure(monkeypatch):
    operation_result = OperationResult(False, 1, "Server template not found.")
    mock_add = mock.Mock(return_value=operation_result)
    application = SimpleNamespace(add_server=mock_add)
    monkeypatch.setattr(ProjectWorkspace, "open", mock.Mock(return_value=application))

    result = runner.invoke(
        cli.app,
        [
            "server",
            "add",
            "--project", "proj",
            "--password",
            "pw",
            "--server-template",
            "template",
            "--ip",
            "1.2.3.4",
            "--root-pw",
            "secret",
        ],
    )

    assert result.exit_code == 1
    assert "Server template not found." in result.stderr
    mock_add.assert_called_once()


def test_server_add_success(monkeypatch):
    operation_result = OperationResult(True, 0, "Added server 1.2.3.4.")
    mock_add = mock.Mock(return_value=operation_result)
    application = SimpleNamespace(add_server=mock_add)
    monkeypatch.setattr(ProjectWorkspace, "open", mock.Mock(return_value=application))

    result = runner.invoke(
        cli.app,
        [
            "server",
            "add",
            "--project", "proj",
            "--password",
            "pw",
            "--server-template",
            "template",
            "--ip",
            "1.2.3.4",
            "--root-pw",
            "secret",
            "--param",
            "CUSTOM=value",
        ],
    )

    assert result.exit_code == 0
    assert "Added server 1.2.3.4." in result.stdout
    mock_add.assert_called_once()
    _, kwargs = mock_add.call_args
    assert kwargs["extra_params"]["CUSTOM"] == "value"


def test_server_setup_maps_positional_ip(monkeypatch):
    operation_result = OperationResult(True, 0, "Server setup complete.")
    mock_setup = _patch_application(monkeypatch, "setup_server", operation_result)

    result = runner.invoke(
        cli.app,
        ["server", "setup", "--project", "proj", "1.2.3.4", "--password", "pw"],
    )

    assert result.exit_code == 0
    assert "Server setup complete." in result.stdout
    mock_setup.assert_called_once_with(ip="1.2.3.4")


def test_service_list_no_services(monkeypatch):
    operation_result = OperationResult(True, 0, "No services found.", {"services": []})
    _patch_application(monkeypatch, "list_services", operation_result)

    result = runner.invoke(cli.app, ["service", "list", "--project", "proj", "--password", "pw"])

    assert result.exit_code == 0
    assert "No services found." in result.stdout


def test_service_list_outputs(monkeypatch):
    payload = {
        "services": [
            {
                "name": "svc",
                "bundle_name": "work-server",
                "service_config_id": "svc-template",
                "server_ip": "1.1.1.1",
            }
        ]
    }
    operation_result = OperationResult(
        True, 0, "Services retrieved successfully.", payload
    )
    _patch_application(monkeypatch, "list_services", operation_result)

    result = runner.invoke(cli.app, ["service", "list", "--project", "proj", "--password", "pw"])

    assert result.exit_code == 0
    assert "Services" in result.stdout
    assert "| Service" in result.stdout
    assert "| svc" in result.stdout
    assert "Bundle" in result.stdout
    assert "work-server" in result.stdout
    assert "svc-template" in result.stdout
    assert "1.1.1.1" in result.stdout


def test_service_list_identifies_apps(monkeypatch):
    payload = {"services": [{"name": "notes", "service_config_id": "memos", "server_ip": "1.1.1.1", "capabilities": ["app", "web_ui"]}]}
    _patch_application(monkeypatch, "list_services", OperationResult(True, 0, "Services retrieved.", payload))
    result = runner.invoke(cli.app, ["service", "list", "--project", "proj", "--password", "pw"])
    assert result.exit_code == 0
    assert "App" in result.stdout
    assert "notes" in result.stdout


def test_service_logs_infers_optional_values_and_defaults(monkeypatch):
    operation_result = OperationResult(True, 0, "Logs retrieved.", {"logs": "line"})
    mock_logs = _patch_application(monkeypatch, "service_logs", operation_result)

    result = runner.invoke(
        cli.app,
        ["service", "logs", "--project", "proj", "api", "--password", "pw"],
    )

    assert result.exit_code == 0
    assert "line" in result.stdout
    mock_logs.assert_called_once_with(name="api", label=None, tail=200)


def test_server_logs_uses_workspace_contract(monkeypatch):
    operation = _patch_application(
        monkeypatch, "server_logs", OperationResult(True, 0, "ok", {"logs": "journal line"})
    )
    result = runner.invoke(
        cli.app, ["server", "logs", "example", "--project", "proj", "--password", "pw", "--tail", "5"]
    )
    assert result.exit_code == 0
    assert "journal line" in result.stdout
    operation.assert_called_once_with(ip="example", label=None, tail=5)


def test_model_list_maps_registry_alias(monkeypatch):
    operation_result = OperationResult(True, 0, "No models found.", {"models": []})
    mock_list = _patch_application(monkeypatch, "list_models", operation_result)

    result = runner.invoke(
        cli.app,
        ["model", "list", "--project", "proj", "-r", "registry", "--password", "pw"],
    )

    assert result.exit_code == 0
    assert "No models found." in result.stdout
    mock_list.assert_called_once_with(registry_name="registry")


def test_server_configs_list_no_configs(monkeypatch):
    operation_result = OperationResult(
        True, 0, "No server configs found.", {"configs": []}
    )
    monkeypatch.setattr(
        ProjectWorkspace,
        "list_server_configs",
        mock.Mock(return_value=operation_result),
    )

    result = runner.invoke(cli.app, ["server", "configs", "list"])

    assert result.exit_code == 0
    assert "No server configs found." in result.stdout


def test_server_configs_list_outputs(monkeypatch):
    payload = {"configs": [{"id": "srv", "path": "servers/srv.yaml"}]}
    operation_result = OperationResult(True, 0, "Server configs retrieved.", payload)
    monkeypatch.setattr(
        ProjectWorkspace,
        "list_server_configs",
        mock.Mock(return_value=operation_result),
    )

    result = runner.invoke(cli.app, ["server", "configs", "list"])

    assert result.exit_code == 0
    assert "Server Configs" in result.stdout
    assert "| ID" in result.stdout
    assert "| srv" in result.stdout
    assert "servers/srv.yaml" in result.stdout


def test_service_configs_list_no_configs(monkeypatch):
    operation_result = OperationResult(
        True, 0, "No service configs found.", {"configs": []}
    )
    monkeypatch.setattr(
        ProjectWorkspace,
        "list_service_configs",
        mock.Mock(return_value=operation_result),
    )

    result = runner.invoke(cli.app, ["service", "configs", "list"])

    assert result.exit_code == 0
    assert "No service configs found." in result.stdout


def test_service_configs_list_outputs(monkeypatch):
    payload = {"configs": [{"id": "svc", "path": "services/svc.yaml"}]}
    operation_result = OperationResult(True, 0, "Service configs retrieved.", payload)
    monkeypatch.setattr(
        ProjectWorkspace,
        "list_service_configs",
        mock.Mock(return_value=operation_result),
    )

    result = runner.invoke(cli.app, ["service", "configs", "list"])

    assert result.exit_code == 0
    assert "Service Configs" in result.stdout
    assert "| ID" in result.stdout
    assert "| svc" in result.stdout
    assert "services/svc.yaml" in result.stdout


@pytest.mark.parametrize("kind", ["server", "service"])
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("empty", [False, True])
def test_templates_discover_configs_without_project(monkeypatch, tmp_path, kind, as_json, empty):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MLOX_PROJECT_PATH", raising=False)
    monkeypatch.delenv("MLOX_PROJECT_PASSWORD", raising=False)
    open_project = mock.Mock(side_effect=AssertionError("Templates must not open a project"))
    monkeypatch.setattr(ProjectWorkspace, "open", open_project)
    # Exercise the workspace/use-case path, including every discovered template.
    configs = [] if empty else [
        SimpleNamespace(id="builtin", path="builtin/config.yaml"),
        SimpleNamespace(id="plugin", path="plugin/config.yaml"),
    ]
    discover = mock.Mock(return_value=configs)
    monkeypatch.setattr(f"mlox.project.workspace.load_all_{kind}_configs", discover)

    prefix = ["--output", "json"] if as_json else []
    result = runner.invoke(cli.app, [*prefix, kind, "templates"])

    assert result.exit_code == 0, result.stdout
    discover.assert_called_once_with()
    open_project.assert_not_called()
    if as_json:
        payload = json.loads(result.stdout)
        assert payload["success"] is True
        assert payload["data"]["configs"] == [
            {"id": config.id, "path": config.path} for config in configs
        ]
    elif empty:
        assert f"No {kind} configs found." in result.stdout
    else:
        assert f"{kind.title()} Templates" in result.stdout
        assert "| ID" in result.stdout
        assert "| Path" in result.stdout
        for config in configs:
            assert config.id in result.stdout
            assert config.path in result.stdout


@pytest.mark.parametrize("kind", ["server", "service"])
def test_templates_are_discoverable_in_help_and_schema(kind):
    result = runner.invoke(cli.app, [kind, "--help"])
    assert result.exit_code == 0
    assert "templates" in result.stdout
    result = runner.invoke(cli.app, ["schema"])
    assert result.exit_code == 0
    group = next(c for c in json.loads(result.stdout)["cli"]["commands"] if c["path"][-1] == kind)
    command = next(c for c in group["commands"] if c["path"][-1] == "templates")
    assert not any(p["name"] in {"project", "password"} for p in command["parameters"])


def _fake_textual_serve(monkeypatch):
    import types

    servers = []

    class Server:
        def __init__(self, command, **kwargs):
            self.command, self.kwargs, self.served = command, kwargs, False
            servers.append(self)

        def serve(self):
            self.served = True

    module = types.ModuleType("textual_serve.server")
    module.Server = Server
    monkeypatch.setitem(cli.sys.modules, "textual_serve.server", module)
    monkeypatch.delenv("MLOX_TUI", raising=False)
    return servers


def test_start_ui_serves_the_tui_in_the_browser(monkeypatch):
    servers = _fake_textual_serve(monkeypatch)

    result = runner.invoke(cli.app, ["ui"])

    assert result.exit_code == 0
    [server] = servers
    assert server.served
    assert server.command.startswith(cli.sys.executable)
    assert server.command.endswith("mlox/tui/app.py")
    assert server.kwargs == {"host": "localhost", "port": 8000, "title": "MLOX"}
    assert os.environ["MLOX_TUI"] == "true"
    assert "Warning" not in result.output


def test_start_ui_warns_when_listening_beyond_localhost(monkeypatch):
    servers = _fake_textual_serve(monkeypatch)

    result = runner.invoke(cli.app, ["ui", "--host", "0.0.0.0", "--port", "9000"])

    assert result.exit_code == 0
    assert servers[0].kwargs["port"] == 9000
    assert "no login of its own" in result.output


def test_start_tui_invokes_app_with_tui_environment(monkeypatch):
    mock_run = mock.Mock(return_value=mock.Mock(returncode=0))
    monkeypatch.setattr(cli.subprocess, "run", mock_run)

    result = runner.invoke(cli.app, ["tui"])

    assert result.exit_code == 0
    mock_run.assert_called_once()
    call_args = mock_run.call_args
    command = call_args.args[0]
    assert command[0] == cli.sys.executable
    assert command[1].endswith("mlox/tui/app.py")
    assert call_args.kwargs["check"] is False
    assert call_args.kwargs["env"]["MLOX_TUI"] == "true"


def test_start_tui_exits_with_textual_return_code(monkeypatch):
    mock_run = mock.Mock(return_value=mock.Mock(returncode=7))
    monkeypatch.setattr(cli.subprocess, "run", mock_run)

    result = runner.invoke(cli.app, ["tui"])

    assert result.exit_code == 7


def test_project_new_prints_canonical_project_path_without_password(monkeypatch, tmp_path):
    application = SimpleNamespace(
        project_created=mock.Mock(
            return_value=OperationResult(True, 0, "created")
        )
    )
    monkeypatch.setattr(
        ProjectWorkspace,
        "create",
        mock.Mock(return_value=application),
    )
    result = runner.invoke(
        cli.app,
        ["project", "new", str(tmp_path / "demo"), "--password", "super-secret"],
    )
    assert result.exit_code == 0
    assert str((tmp_path / "demo.mlox").resolve()) in result.stdout
    assert "super-secret" not in result.stdout
    assert "MLOX_PROJECT_PATH" in result.stdout
