"""Unit tests for the Forgejo private Git forge service."""
from __future__ import annotations

import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from mlox.config import load_service_config_by_id
from mlox.service import ServiceCapability
from mlox.services.forgejo.docker import ForgejoDockerService
from mlox.utils import dataclass_to_dict, dict_to_dataclass

CONFIG_ID = "forgejo-17.0.2-docker"


class FakeExecutor:
    def __init__(self, exec_result="MLOX_FORGEJO_ADMIN_READY"):
        self.files = {}
        self.modes = {}
        self.down = []
        self.up = []
        self.commands = []
        self.exec_result = exec_result

    def fs_create_dir(self, conn, path):
        pass

    def fs_set_permissions(self, conn, path, mode):
        self.modes[path] = mode

    def fs_write_file(self, conn, path, content):
        self.files[path] = content

    def docker_up(self, conn, path, env):
        self.up.append((path, env))

    def docker_down(self, conn, path, env, remove_volumes=False):
        self.down.append(remove_volumes)

    def execute(self, conn, command, **kwargs):
        self.commands.append((command, kwargs))
        return self.exec_result


def make_forgejo(**params) -> ForgejoDockerService:
    config = load_service_config_by_id(CONFIG_ID)
    assert config is not None
    values = {
        "${MLOX_USER_HOME}": "/home/mlox",
        "${MLOX_AUTO_PORT_WEB_UI}": "14443",
        "${MLOX_AUTO_PORT_SSH}": "12222",
        "${MLOX_AUTO_USER}": "mlox_abcde",
    }
    values.update(params)
    service = config.instantiate_service(values)
    assert isinstance(service, ForgejoDockerService)
    service.exec = FakeExecutor()
    return service


def _compose(service):
    return yaml.safe_load(service.exec.files[f"{service.target_path}/docker-compose.yaml"])


def _env(service):
    content = service.exec.files[f"{service.target_path}/service.env"]
    return dict(line.split("=", 1) for line in content.splitlines() if line)


def test_descriptor_declares_ports_capabilities_and_pinned_image():
    config = load_service_config_by_id(CONFIG_ID)
    assert config is not None
    assert config.ports == {"web_ui": 3000, "ssh": 2222}
    assert "docker" in config.capabilities["backend"]
    assert {"app", "health", "logs"} <= set(config.capabilities["service"])
    assert all(url.startswith("https://") for url in config.links.values())
    service = make_forgejo()
    assert {ServiceCapability.APP, ServiceCapability.HEALTH, ServiceCapability.LOGS} <= service.capabilities
    service.setup(SimpleNamespace(host="192.0.2.1"))
    assert _compose(service)["services"]["app"]["image"] == "codeberg.org/forgejo/forgejo:17.0.2"


def test_setup_renders_tls_proxy_ssh_port_and_root_url(tmp_path):
    service = make_forgejo()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    compose = _compose(service)
    app, proxy = compose["services"]["app"], compose["services"]["traefik"]

    # HTTPS only through the socket-free Traefik proxy; git over SSH directly.
    assert proxy["ports"] == ["14443:443"]
    assert all("docker.sock" not in mount for mount in proxy["volumes"])
    assert app["ports"] == ["12222:22"]
    assert app["container_name"] == "mlox-app-14443"
    assert "forgejo-data:/data" in app["volumes"]

    env = app["environment"]
    assert env["FORGEJO__server__ROOT_URL"] == "https://192.0.2.1:14443/"
    assert env["FORGEJO__server__SSH_DOMAIN"] == "192.0.2.1"
    assert env["FORGEJO__server__SSH_PORT"] == "12222"
    assert env["FORGEJO__security__INSTALL_LOCK"] == "true"
    assert env["FORGEJO__service__DISABLE_REGISTRATION"] == "true"
    assert env["FORGEJO__service__REQUIRE_SIGNIN_VIEW"] == "true"

    dynamic = yaml.safe_load(service.exec.files[f"{service.target_path}/dynamic.yaml"])
    router = dynamic["http"]["routers"]["app"]
    assert router["tls"] == {}  # self-signed: Traefik default certificate
    assert dynamic["http"]["services"]["app"]["loadBalancer"]["servers"] == [{"url": "http://app:3000"}]

    assert service.service_urls == {
        "Web UI": "https://192.0.2.1:14443",
        "Git SSH": "ssh://git@192.0.2.1:12222",
    }
    assert service.service_ports == {"Web UI": 14443, "SSH": 12222}
    assert service.exec.modes[service.target_path] == "700"
    assert service.exec.modes[f"{service.target_path}/service.env"] == "600"

    if shutil.which("docker"):
        for name in ("docker-compose.yaml", "service.env", "dynamic.yaml"):
            (tmp_path / name).write_text(service.exec.files[f"{service.target_path}/{name}"])
        result = subprocess.run(
            ["docker", "compose", "--env-file", str(tmp_path / "service.env"), "-f", str(tmp_path / "docker-compose.yaml"), "config", "--quiet"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr


def test_service_env_holds_admin_credentials_and_derived_secrets():
    service = make_forgejo()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    env = _env(service)
    assert env["FORGEJO_ADMIN_USER"] == "mlox_abcde"
    assert env["FORGEJO_ADMIN_PASSWORD"] == service.admin_password
    # URL-safe alphabet: no quoting or interpolation issues in Compose env files.
    assert re.fullmatch(r"[A-Za-z0-9_-]{32}", service.admin_password)
    for key in ("FORGEJO_SECRET_KEY", "FORGEJO_INTERNAL_TOKEN", "FORGEJO_JWT_SECRET"):
        assert env[key] and service.admin_password not in env[key]
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", env["FORGEJO_JWT_SECRET"])
    assert len({env["FORGEJO_SECRET_KEY"], env["FORGEJO_INTERNAL_TOKEN"]}) == 2


def test_installations_get_distinct_paths_and_passwords():
    first, second = make_forgejo(), make_forgejo()
    assert first.target_path != second.target_path
    assert first.admin_password != second.admin_password


def test_persisted_service_keeps_admin_password_and_paths():
    service = make_forgejo()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    service.exec = ForgejoDockerService.__dataclass_fields__["exec"].default_factory()
    restored = dict_to_dataclass(dataclass_to_dict(service))
    assert isinstance(restored, ForgejoDockerService)
    assert restored.admin_password == service.admin_password
    assert restored.target_path == service.target_path
    assert restored.ssh_port == 12222
    assert restored.service_ports == service.service_ports


def test_spin_up_creates_admin_without_leaking_password_into_commands():
    service = make_forgejo()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    assert service.spin_up(None) is True
    assert service.exec.up == [(f"{service.target_path}/docker-compose.yaml", f"{service.target_path}/service.env")]
    (command, kwargs), = service.exec.commands
    assert kwargs["sudo"] is True
    assert "docker exec -u git mlox-app-14443" in command
    assert "forgejo admin user create --admin" in command
    assert "grep -qxF" in command  # idempotent on restart
    assert service.admin_password not in command
    assert service.state == "running"


def test_spin_up_fails_when_admin_cannot_be_created():
    service = make_forgejo()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    service.exec.exec_result = None
    with pytest.raises(RuntimeError, match="administrator"):
        service.spin_up(None)
    assert service.state == "error"


def test_stop_and_teardown_preserve_volumes():
    service = make_forgejo()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    service.spin_down(None)
    service.teardown(None)
    assert service.exec.down == [False, False]


def test_get_secrets_exports_admin_credentials():
    service = make_forgejo()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    secrets = service.get_secrets()["forgejo_admin_credentials"]
    assert secrets == {
        "username": "mlox_abcde",
        "password": service.admin_password,
        "url": "https://192.0.2.1:14443",
        "ssh_url": "ssh://git@192.0.2.1:12222",
    }


def test_letsencrypt_uses_public_hostname_for_urls():
    service = make_forgejo(**{"${APP_TLS_MODE}": "letsencrypt", "${APP_HOSTNAME}": "git.example.org"})
    service.setup(SimpleNamespace(host="192.0.2.1"))
    env = _compose(service)["services"]["app"]["environment"]
    assert env["FORGEJO__server__ROOT_URL"] == "https://git.example.org:14443/"
    assert env["FORGEJO__server__SSH_DOMAIN"] == "git.example.org"
    assert service.service_urls["Git SSH"] == "ssh://git@git.example.org:12222"
    assert service.service_ports["ACME HTTP"] == 80


def test_managed_tls_mounts_certificate(monkeypatch):
    service = make_forgejo(**{"${APP_TLS_MODE}": "managed", "${APP_TLS_SECRET_NAME}": "cert", "${APP_TLS_SECRET_MANAGER_UUID}": "manager"})
    monkeypatch.setattr(service, "_load_secret", lambda: {"tls.hostname": "git.example.org", "tls.crt": "cert", "tls.key": "key"})
    monkeypatch.setattr("mlox.services.catalog_apps.docker._validate_certificate", lambda cert, key, host: None)
    service.setup(SimpleNamespace(host="192.0.2.1"))
    proxy = _compose(service)["services"]["traefik"]
    assert "./tls.key:/config/tls.key:ro" in proxy["volumes"]
    assert service.exec.modes[f"{service.target_path}/tls.key"] == "600"
    assert service.service_urls["Web UI"] == "https://git.example.org:14443"


@pytest.mark.parametrize("user", ["admin", "bad user", "-x", "bad/user"])
def test_rejects_invalid_admin_usernames(user):
    with pytest.raises(ValueError, match="username"):
        make_forgejo(**{"${MLOX_AUTO_USER}": user})


@pytest.mark.parametrize("code, expected", [("200", "running"), ("502", "error")])
def test_health_checks_web_ui_through_proxy(code, expected):
    service = make_forgejo()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    service.exec.docker_service_state = lambda conn, container: "running"
    commands = []
    service.exec.execute = lambda conn, command, **kwargs: commands.append(command) or code
    assert service.get_health(None)["status"] == expected
    assert "https://127.0.0.1:14443/api/healthz" in commands[0]


def test_tui_registers_tls_form_for_forgejo():
    from mlox.tui.services.setup import SETUP_HANDLERS, catalog_app

    assert SETUP_HANDLERS[CONFIG_ID] is catalog_app


# --- GitHub repository service against a Forgejo remote -------------------

@pytest.mark.parametrize(
    "link, owner, repo, url",
    [
        ("https://github.com/busysloths/mlox.git", "busysloths", "mlox", "https://github.com/busysloths/mlox"),
        ("git@github.com:busysloths/mlox.git", "busysloths", "mlox", "https://github.com/busysloths/mlox"),
        ("ssh://git@192.0.2.1:12222/team/models.git", "team", "models", "https://192.0.2.1/team/models"),
        ("git@git.example.org:team/models.git", "team", "models", "https://git.example.org/team/models"),
        ("https://git.example.org:14443/team/models.git", "team", "models", "https://git.example.org:14443/team/models"),
    ],
)
def test_repository_service_parses_forgejo_remotes(link, owner, repo, url):
    from mlox.services.github.service import GithubRepoService

    service = GithubRepoService(
        name="repo", service_config_id="github-repo-0.1-beta-docker",
        template="github/mlox.github.yaml", target_path="/home/mlox/repos", link=link,
    )
    assert (service.user_or_org_name, service.repo_name) == (owner, repo)
    assert service.get_url() == url


def test_private_forgejo_clone_uses_deploy_key_over_ssh_port():
    from mlox.services.github.service import GithubRepoService

    calls = []
    service = GithubRepoService(
        name="repo", service_config_id="github-repo-0.1-beta-docker",
        template="github/mlox.github.yaml", target_path="/home/mlox/repos",
        link="ssh://git@192.0.2.1:12222/team/models.git", is_private=True,
    )
    service.exec = SimpleNamespace(
        git_run=lambda conn, args, working_dir, env=None: calls.append((args, working_dir, env)),
        fs_exists_dir=lambda conn, path: path == "/home/mlox/repos/models",
    )
    service.git_clone(None)
    (args, working_dir, env), = calls
    assert args == ["clone", "ssh://git@192.0.2.1:12222/team/models.git"]
    assert working_dir == "/home/mlox/repos"
    assert "-i .ssh/mlox_deploy_models" in env["GIT_SSH_COMMAND"]
    assert service.cloned is True


def test_github_setup_form_builds_forgejo_links():
    from mlox.tui.services import setup as service_setup

    spec = service_setup.github_repo(None, None, SimpleNamespace(name="GitHub"))
    private = spec.params({"owner": "team", "repo": "models", "private": "true", "host": "192.0.2.1:12222"}, None)
    scp = spec.params({"owner": "team", "repo": "models", "private": "true", "host": "git.example.org"}, None)
    public = spec.params({"owner": "team", "repo": "models", "private": "false", "host": "git.example.org:14443"}, None)
    default = spec.params({"owner": "team", "repo": "models", "private": "false", "host": ""}, None)
    assert private["${GITHUB_LINK}"] == "ssh://git@192.0.2.1:12222/team/models.git"
    assert scp["${GITHUB_LINK}"] == "git@git.example.org:team/models.git"
    assert public["${GITHUB_LINK}"] == "https://git.example.org:14443/team/models.git"
    assert default["${GITHUB_LINK}"] == "https://github.com/team/models.git"
