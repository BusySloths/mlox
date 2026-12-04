from __future__ import annotations

import os
from typing import Optional, Tuple

import typer

from mlox.application.result import OperationResult
from mlox.cli.common import handle_result
from mlox.project import ProjectWorkspace
from mlox.project.repository import (
    InvalidProjectPasswordError,
    ProjectNotFoundError,
    ProjectStorageError,
)

PROJECT_ENVVAR = "MLOX_PROJECT_PATH"
PASSWORD_ENVVAR = "MLOX_PROJECT_PASSWORD"


def resolve_project(raw: Optional[str]) -> str:
    if raw:
        return raw
    env_value = os.getenv(PROJECT_ENVVAR) or os.getenv("MLOX_PROJECT_NAME")
    if env_value:
        return env_value
    raise typer.BadParameter(
        f"Provide a project file or set {PROJECT_ENVVAR}.",
        param_hint="project",
    )


def resolve_password(
    raw: Optional[str],
    prompt_text: str = "Password for the project",
) -> str:
    if raw:
        return raw
    env_value = os.getenv(PASSWORD_ENVVAR)
    if env_value:
        return env_value
    from mlox.cli.common import json_output
    if json_output():
        raise typer.BadParameter(f"Set {PASSWORD_ENVVAR} or provide --password.", param_hint="password")
    return typer.prompt(prompt_text, hide_input=True)


def resolve_credentials(
    project: Optional[str],
    password: Optional[str],
    prompt_text: str = "Password for the project",
) -> Tuple[str, str]:
    return resolve_project(project), resolve_password(password, prompt_text)


def open_workspace(project: Optional[str], password: Optional[str]) -> ProjectWorkspace:
    """Resolve CLI credentials and report expected open failures without details."""
    project_path, project_password = resolve_credentials(project, password)
    try:
        return ProjectWorkspace.open(project_path, project_password)
    except ProjectNotFoundError:
        message = "Project not found."
    except InvalidProjectPasswordError:
        # SQLCipher cannot reliably distinguish a bad key from a damaged file.
        message = "Invalid project password or unreadable project."
    except (ProjectStorageError, OSError):
        message = "Could not open project."
    handle_result(OperationResult(False, 1, message))
    raise AssertionError("Failed workspace opens must exit")
