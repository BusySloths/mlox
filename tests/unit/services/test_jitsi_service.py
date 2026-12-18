"""Jitsi deployment configuration and lifecycle contracts."""
from types import SimpleNamespace

import pytest
import yaml

from mlox.config import load_service_config_by_id
from mlox.services.jitsi.docker import JitsiDockerService
from mlox.utils import dataclass_to_dict, dict_to_dataclass
from tests.unit.services.test_hedgedoc_service import FakeExecutor


def make_service(**params):
    config = load_service_config_by_id("jitsi-stable-10741-docker")
    assert config.ports == {"web_ui": 8443, "jvb_udp": 10000}
    values = {"${MLOX_USER_HOME}": "/home/mlox", "${MLOX_AUTO_PORT_WEB_UI}": "14443",
              "${MLOX_AUTO_PORT_JVB_UDP}": "10001"}
    values.update(params)
    service = config.instantiate_service(values)
    assert isinstance(service, JitsiDockerService)
    service.exec = FakeExecutor()
    return service


def test_stack_signaling_media_and_private_credentials():
    service = make_service()
    service.setup(SimpleNamespace(host="192.0.2.1"))
    config = yaml.safe_load(service.exec.files[f"{service.target_path}/docker-compose.yaml"])
    services = config["services"]
    assert set(services) == {"app", "prosody", "jicofo", "jvb", "traefik"}
    assert services["traefik"]["ports"] == ["14443:443"]
    assert services["jvb"]["ports"] == ["10001:10001/udp"]
    for name in ("app", "prosody", "jicofo"):
        assert "ports" not in services[name]
    for name in ("app", "prosody", "jicofo", "jvb"):
        assert services[name]["environment"]["ENABLE_AUTH"] == "0"
        assert services[name]["environment"]["PUBLIC_URL"] == "https://192.0.2.1:14443"
        assert services[name]["image"].endswith(":stable-10741")
    assert services["jvb"]["environment"]["JVB_ADVERTISE_IPS"] == "192.0.2.1"
    assert services["jvb"]["environment"]["JVB_WS_SERVER_ID"] == "jvb"
    assert services["jvb"]["environment"]["JVB_PORT"] == "10001"
    assert services["app"]["environment"]["DISABLE_HTTPS"] == "1"
    assert services["app"]["environment"]["XMPP_BOSH_URL_BASE"] == "http://prosody:5280"
    assert service.service_ports == {"Web UI": 14443, "JVB UDP": 10001}
    env = service.exec.files[f"{service.target_path}/service.env"]
    assert service.jicofo_password in env and service.jvb_password in env
    assert service.exec.modes[f"{service.target_path}/service.env"] == "600"
    assert service.get_secrets() == {}


def test_credentials_survive_reload_and_setup():
    service = make_service()
    other = make_service()
    assert service.jvb_password != other.jvb_password
    assert service.jicofo_password != other.jicofo_password
    service.exec = JitsiDockerService.__dataclass_fields__["exec"].default_factory()
    restored = dict_to_dataclass(dataclass_to_dict(service))
    assert restored.jvb_password == service.jvb_password
    assert restored.jicofo_password == service.jicofo_password
    assert restored.target_path == service.target_path


def test_hostname_changes_web_url_but_not_media_address():
    service = make_service(**{"${APP_HOSTNAME}": "meet.example.org"})
    _, config, _, _ = service._configuration(SimpleNamespace(host="192.0.2.1"))
    assert config["services"]["app"]["environment"]["PUBLIC_URL"] == "https://meet.example.org:14443"
    assert config["services"]["jvb"]["environment"]["JVB_ADVERTISE_IPS"] == "192.0.2.1"


def test_stop_and_removal_retain_data():
    service = make_service()
    service.spin_down(None)
    service.teardown(None)
    assert service.exec.down == [False, False]


@pytest.mark.parametrize("port", ["0", "65536", "bad"])
def test_invalid_udp_port(port):
    with pytest.raises(ValueError):
        make_service(**{"${MLOX_AUTO_PORT_JVB_UDP}": port})


def test_tui_exposes_standard_tls_form():
    from mlox.tui.services.setup import SETUP_HANDLERS, catalog_app
    assert SETUP_HANDLERS["jitsi-stable-10741-docker"] is catalog_app
