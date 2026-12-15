"""Unit tests for the HedgeDoc collaborative Markdown editor service."""
from __future__ import annotations

import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from mlox.config import load_service_config_by_id
from mlox.service import ServiceCapability
from mlox.services.hedgedoc.docker import HedgeDocDockerService
from mlox.utils import dataclass_to_dict, dict_to_dataclass

CONFIG_ID = "hedgedoc-1.12.3-docker"


class FakeExecutor:
    def __init__(self):
        self.files = {}
        self.modes = {}
        self.down = []
        self.up = []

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

    def docker_service_state(self, conn, container):
        return "running"

    def execute(self, conn, command, **kwargs):
        return ""


def make_hedgedoc(**params) -> HedgeDocDockerService:
    config = load_service_config_by_id(CONFIG_ID)
    assert config is not None
    values = {
        "${MLOX_USER_HOME}": "/home/mlox",
        "${MLOX_AUTO_PORT_WEB_UI}": "14443",
    }
    values.update(params)
    service = config.instantiate_service(values)
    assert isinstance(service, HedgeDocDockerService)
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
    assert config.ports == {"web_ui": 3000}
    assert "docker" in config.capabilities["backend"]
    assert {"app", "health", "logs"} <= set(config.capabilities["service"])
    service = make_hedgedoc()
    assert {ServiceCapability.APP, ServiceCapability.HEALTH, ServiceCapability.LOGS} <= service.capabilities
    service.setup(SimpleNamespace(host="192.0.2.1"))
    assert _compose(service)["services"]["app"]["image"] == "quay.io/hedgedoc/hedgedoc:1.12.3"


def test_setup_renders_tls_proxy_and_database(tmp_path):
    service = make_hedgedoc()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    compose = _compose(service)
    app, db, proxy = compose["services"]["app"], compose["services"]["db"], compose["services"]["traefik"]

    # HTTPS only through the socket-free Traefik proxy; no ports on app or db.
    assert proxy["ports"] == ["14443:443"]
    assert all("docker.sock" not in mount for mount in proxy["volumes"])
    assert "ports" not in app
    assert "ports" not in db
    assert app["container_name"] == "mlox-app-14443"
    assert "hedgedoc-uploads:/hedgedoc/public/uploads" in app["volumes"]
    assert "hedgedoc-db:/var/lib/postgresql/data" in db["volumes"]

    env = app["environment"]
    assert env["CMD_DOMAIN"] == "192.0.2.1"
    assert env["CMD_PROTOCOL_USESSL"] == "true"
    assert env["CMD_URL_ADDPORT"] == "true"
    assert env["CMD_HSTS_ENABLE"] == "true"
    assert env["CMD_DB_URL"] == "postgres://hedgedoc:${HEDGEDOC_DB_PASSWORD}@db:5432/hedgedoc"

    dynamic = yaml.safe_load(service.exec.files[f"{service.target_path}/dynamic.yaml"])
    router = dynamic["http"]["routers"]["app"]
    assert router["tls"] == {}  # self-signed: Traefik default certificate
    assert dynamic["http"]["services"]["app"]["loadBalancer"]["servers"] == [{"url": "http://app:3000"}]

    assert service.service_urls == {"Web UI": "https://192.0.2.1:14443"}
    assert service.service_ports == {"Web UI": 14443}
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


def test_service_env_holds_generated_database_password():
    service = make_hedgedoc()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    env = _env(service)
    assert env["HEDGEDOC_DB_PASSWORD"] == service.db_password
    assert re.fullmatch(r"[A-Za-z0-9_-]{32}", service.db_password)


def test_installations_get_distinct_paths_and_passwords():
    first, second = make_hedgedoc(), make_hedgedoc()
    assert first.target_path != second.target_path
    assert first.db_password != second.db_password


def test_persisted_service_keeps_db_password_and_paths():
    service = make_hedgedoc()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    service.exec = HedgeDocDockerService.__dataclass_fields__["exec"].default_factory()
    restored = dict_to_dataclass(dataclass_to_dict(service))
    assert isinstance(restored, HedgeDocDockerService)
    assert restored.db_password == service.db_password
    assert restored.target_path == service.target_path
    assert restored.service_ports == service.service_ports


def test_spin_up_starts_compose_stack():
    service = make_hedgedoc()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    assert service.spin_up(None) is True
    assert service.exec.up == [(f"{service.target_path}/docker-compose.yaml", f"{service.target_path}/service.env")]
    assert service.state == "running"


def test_stop_and_teardown_preserve_volumes():
    service = make_hedgedoc()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    service.spin_down(None)
    service.teardown(None)
    assert service.exec.down == [False, False]


def test_get_secrets_is_empty():
    service = make_hedgedoc()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    assert service.get_secrets() == {}


def test_letsencrypt_uses_public_hostname_for_url():
    service = make_hedgedoc(**{"${APP_TLS_MODE}": "letsencrypt", "${APP_HOSTNAME}": "notes.example.org"})
    service.setup(SimpleNamespace(host="192.0.2.1"))
    env = _compose(service)["services"]["app"]["environment"]
    assert env["CMD_DOMAIN"] == "notes.example.org"
    assert service.service_urls["Web UI"] == "https://notes.example.org:14443"
    assert service.service_ports["ACME HTTP"] == 80


def test_managed_tls_mounts_certificate(monkeypatch):
    service = make_hedgedoc(**{"${APP_TLS_MODE}": "managed", "${APP_TLS_SECRET_NAME}": "cert", "${APP_TLS_SECRET_MANAGER_UUID}": "manager"})
    monkeypatch.setattr(service, "_load_secret", lambda: {"tls.hostname": "notes.example.org", "tls.crt": "cert", "tls.key": "key"})
    monkeypatch.setattr("mlox.services.catalog_apps.docker._validate_certificate", lambda cert, key, host: None)
    service.setup(SimpleNamespace(host="192.0.2.1"))
    proxy = _compose(service)["services"]["traefik"]
    assert "./tls.key:/config/tls.key:ro" in proxy["volumes"]
    assert service.exec.modes[f"{service.target_path}/tls.key"] == "600"
    assert service.service_urls["Web UI"] == "https://notes.example.org:14443"


@pytest.mark.parametrize("code, expected", [("200", "running"), ("502", "error")])
def test_health_checks_web_ui_through_proxy(code, expected):
    service = make_hedgedoc()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    commands = []
    service.exec.execute = lambda conn, command, **kwargs: commands.append(command) or code
    assert service.get_health(None)["status"] == expected
    assert "https://127.0.0.1:14443/" in commands[0]


def test_tui_registers_tls_form_for_hedgedoc():
    from mlox.tui.services.setup import SETUP_HANDLERS, catalog_app

    assert SETUP_HANDLERS[CONFIG_ID] is catalog_app
