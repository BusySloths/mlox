"""Regression contract for safe, shared CLI workspace-open failures."""

import json
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from mlox import cli
from mlox.cli import context
from mlox.project import ProjectWorkspace
from mlox.project.repository import (
    InvalidProjectPasswordError,
    ProjectNotFoundError,
    ProjectStorageError,
)


runner = CliRunner()
PROJECT = "/private/customer-sensitive/project.mlox"
PASSWORD = "workspace-password-must-not-leak"
RAW_ERROR = f"backend-secret: cannot read {PROJECT} with password={PASSWORD}"
COMMANDS = [
    pytest.param(("server", "list"), id="generated-server"),
    pytest.param(("service", "list"), id="generated-service"),
    pytest.param(("model", "deploy", "--name", "registry:model:1", "--target", "host"), id="model-deploy"),
    pytest.param(("firewall", "access-add"), id="generated-firewall"),
    pytest.param(("firewall", "access-hold"), id="firewall-hold"),
]
ERRORS = [
    pytest.param(ProjectNotFoundError, "Project not found.", id="not-found"),
    pytest.param(InvalidProjectPasswordError, "Invalid project password or unreadable project.", id="invalid-password"),
    pytest.param(ProjectStorageError, "Could not open project.", id="storage"),
    pytest.param(OSError, "Could not open project.", id="os-error"),
    pytest.param(PermissionError, "Could not open project.", id="permission-error"),
]


@pytest.fixture(autouse=True)
def isolated_credentials(monkeypatch, tmp_path):
    # Prevent the root CLI's dotenv loading and the caller's environment from
    # supplying credentials to tests intended to exercise missing arguments.
    monkeypatch.chdir(tmp_path)
    for key in ("MLOX_PROJECT_PATH", "MLOX_PROJECT_NAME", "MLOX_PROJECT_PASSWORD"):
        monkeypatch.delenv(key, raising=False)


def credentials(monkeypatch, source, project=PROJECT, password=PASSWORD):
    if source == "environment":
        monkeypatch.setenv("MLOX_PROJECT_PATH", project)
        monkeypatch.setenv("MLOX_PROJECT_PASSWORD", password)
        return []
    return ["--project", project, "--password", password]


def assert_safe_failure(result, message, as_json, *sensitive):
    assert result.exit_code == 1, (result.output, result.exception)
    assert isinstance(result.exception, SystemExit)
    for value in (PROJECT, PASSWORD, RAW_ERROR, "backend-secret", "Traceback", *sensitive):
        assert value not in result.output
    if as_json:
        assert json.loads(result.stdout) == {
            "success": False,
            "code": 1,
            "message": message,
            "data": None,
            "error": "operation_failed",
        }
        assert result.stderr == ""
    else:
        assert result.stdout == ""
        assert result.stderr.strip() == f"[ERROR] {message}"


@pytest.mark.parametrize("command,as_json", [
    pytest.param(case.values[0], as_json, id=f"{case.id}-{'json' if as_json else 'text'}")
    for case in COMMANDS
    for as_json in (False, True)
    if not (as_json and case.values[0] == ("firewall", "access-hold"))
])
@pytest.mark.parametrize("error_type,message", ERRORS)
@pytest.mark.parametrize("source", ["explicit", "environment"])
def test_workspace_open_errors_are_safe(monkeypatch, command, error_type, message, source, as_json):
    open_project = Mock(side_effect=error_type(RAW_ERROR))
    monkeypatch.setattr(ProjectWorkspace, "open", open_project)
    options = credentials(monkeypatch, source)
    prefix = ["--output", "json"] if as_json else []

    result = runner.invoke(cli.app, [*prefix, *command, *options])

    assert_safe_failure(result, message, as_json)
    open_project.assert_called_once_with(PROJECT, PASSWORD)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("missing", ["project", "password"])
def test_json_missing_credentials_remain_argument_errors(monkeypatch, command, missing):
    open_project = Mock(side_effect=AssertionError("must validate before opening"))
    monkeypatch.setattr(ProjectWorkspace, "open", open_project)
    prompt = Mock(side_effect=AssertionError("JSON mode must not prompt"))
    monkeypatch.setattr("typer.prompt", prompt)
    options = ["--password", PASSWORD] if missing == "project" else ["--project", PROJECT]

    result = runner.invoke(cli.app, ["--output", "json", *command, *options])

    assert result.exit_code == 2, (result.output, result.exception)
    payload = json.loads(result.stdout)
    assert payload["success"] is False
    assert payload["code"] == 2
    assert payload["error"] == "invalid_arguments"
    assert PASSWORD not in result.output
    assert PROJECT not in result.output
    open_project.assert_not_called()
    prompt.assert_not_called()


@pytest.mark.parametrize("command", [
    ("server", "exec", "--ip", "host"),
    ("model", "deploy", "--target", "host"),
    ("service", "logs", "collector", "--tail", "not-an-integer"),
])
def test_json_invalid_arguments_are_not_workspace_failures(monkeypatch, command):
    open_project = Mock()
    monkeypatch.setattr(ProjectWorkspace, "open", open_project)
    result = runner.invoke(cli.app, ["--output", "json", *command, *credentials(monkeypatch, "explicit")])
    assert result.exit_code == 2, (result.output, result.exception)
    assert json.loads(result.stdout)["error"] == "invalid_arguments"
    open_project.assert_not_called()


def test_firewall_hold_rejects_json_before_opening(monkeypatch):
    open_project = Mock()
    monkeypatch.setattr(ProjectWorkspace, "open", open_project)
    result = runner.invoke(cli.app, ["--output", "json", "firewall", "access-hold", *credentials(monkeypatch, "explicit")])
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"] == "invalid_arguments"
    assert "interactive" in payload["message"]
    assert PASSWORD not in result.output
    assert PROJECT not in result.output
    open_project.assert_not_called()


def test_shared_adapter_returns_open_workspace(monkeypatch):
    workspace = object()
    open_project = Mock(return_value=workspace)
    monkeypatch.setattr(ProjectWorkspace, "open", open_project)
    assert context.open_workspace(PROJECT, PASSWORD) is workspace
    open_project.assert_called_once_with(PROJECT, PASSWORD)


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("scenario", ["missing", "wrong-password", "unreadable"])
def test_real_project_open_failures(tmp_path, monkeypatch, as_json, scenario):
    project = tmp_path / "private-project.mlox"
    if scenario == "wrong-password":
        ProjectWorkspace.create(str(project), "correct-project-password")
        message = "Invalid project password or unreadable project."
    elif scenario == "unreadable":
        project.write_bytes(b"not a readable project database")
        message = "Invalid project password or unreadable project."
    else:
        message = "Project not found."
    prefix = ["--output", "json"] if as_json else []
    result = runner.invoke(cli.app, [*prefix, "server", "list", *credentials(monkeypatch, "explicit", str(project))])
    assert_safe_failure(result, message, as_json, str(project), "correct-project-password")
    if scenario == "missing":
        assert not project.exists()
