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
        assert services[name]["environment"]["ENABLE_AUTH"] == "1"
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


def test_reload_checks_every_component_and_normalizes_inspect_output():
    service = make_service()
    assert set(service.compose_service_names) == {"app", "prosody", "jicofo", "jvb", "traefik"}
    service.exec.docker_service_state = lambda conn, name: "running\n"
    assert service.check(None)["status"] == "running"
    service.exec.docker_service_state = lambda conn, name: "restarting\n" if name.endswith("-jvb") else "running\n"
    assert service.check(None)["status"] != "running"


def test_external_proxy_origin_is_used_for_signaling_only():
    service = make_service(**{"${JITSI_PUBLIC_URL}": "https://meet.example.org"})
    _, config, dynamic, _ = service._configuration(SimpleNamespace(host="192.0.2.1"))
    for name in ("app", "prosody", "jicofo", "jvb"):
        assert config["services"][name]["environment"]["PUBLIC_URL"] == "https://meet.example.org"
    assert config["services"]["jvb"]["environment"]["JVB_ADVERTISE_IPS"] == "192.0.2.1"
    assert dynamic["http"]["routers"]["app"]["rule"] == "Host(`192.0.2.1`)"


@pytest.mark.parametrize("url", [
    "http://meet.example.org", "https://user:pass@meet.example.org",
    "https://meet.example.org/path", "https://meet.example.org:70000",
])
def test_invalid_public_origin(url):
    with pytest.raises(ValueError):
        make_service(**{"${JITSI_PUBLIC_URL}": url})


def test_start_does_not_claim_readiness():
    service = make_service()
    service.spin_up(None)
    assert service.state == "starting"


def test_health_after_reload_accepts_newline_terminated_container_states():
    service = make_service()
    service.service_urls["Web UI"] = "https://192.0.2.1:14443"
    service.exec.docker_service_state = lambda conn, name: "running\n"
    service.exec.execute = lambda *args, **kwargs: "200\n"
    assert service.get_health(None)["healthy"] is True


def test_setup_form_materializes_external_origin():
    from mlox.tui.services.setup import catalog_app
    config = load_service_config_by_id("jitsi-stable-10741-docker")
    form = catalog_app(None, None, config)
    assert any(field.name == "jitsi_public_url" for field in form.fields)
    assert form.materialize({"jitsi_public_url": "https://meet.example.org"}, None)["${JITSI_PUBLIC_URL}"] == (
        "https://meet.example.org"
    )


def test_health_migrates_original_saved_container_mapping_without_redeployment():
    service = make_service()
    service.exec = JitsiDockerService.__dataclass_fields__["exec"].default_factory()
    saved = dataclass_to_dict(service)
    saved.pop("public_url", None)
    saved["compose_service_names"] = {"Application": "mlox-app-14443", "Traefik": "mlox-app-proxy-14443"}
    restored = dict_to_dataclass(saved)
    restored.exec = FakeExecutor()
    restored.service_urls["Web UI"] = "https://192.0.2.1:14443"
    checked = []
    restored.exec.docker_service_state = lambda conn, name: checked.append(name) or "running\n"
    restored.exec.execute = lambda *args, **kwargs: "200\n"
    assert restored.get_health(None)["healthy"] is True
    assert set(checked) == {
        "mlox-app-14443", "mlox-app-14443-prosody", "mlox-app-14443-jicofo",
        "mlox-app-14443-jvb", "mlox-app-proxy-14443",
    }


def test_unknown_health_explains_each_container_state():
    service = make_service()
    service.exec.docker_service_state = lambda conn, name: "restarting" if name.endswith("-jvb") else "running"
    result = service.get_health(None)
    assert result["healthy"] is False
    assert "jvb=restarting" in result["detail"]
    assert "prosody=running" in result["detail"]


@pytest.mark.parametrize("proxy_host", ["192.0.2.1", "192.0.2.2"])
def test_proxy_endpoint_supplies_backend_host_for_local_and_remote_gateways(proxy_host):
    service = make_service()
    service.service_urls["Web UI"] = "https://192.0.2.1:14443"
    endpoint = service.get_proxy_endpoint(app_host="192.0.2.1", proxy_host=proxy_host)
    assert endpoint["host_header"] == "192.0.2.1"
    host = "host.docker.internal" if proxy_host == "192.0.2.1" else "192.0.2.1"
    assert endpoint["url"] == f"https://{host}:14443"


def test_organizer_auth_config_protects_main_domain_and_allows_guests():
    service = make_service()
    _, config, _, _ = service._configuration(SimpleNamespace(host="192.0.2.1"))
    for name in ("app", "prosody", "jicofo"):
        env = config["services"][name]["environment"]
        assert env["ENABLE_AUTH"] == "1"
        assert env["AUTH_TYPE"] == "internal"
        assert env["ENABLE_GUESTS"] == "1"
        assert env["XMPP_GUEST_DOMAIN"] == "guest.meet.jitsi"
    env = config["services"]["jicofo"]["environment"]
    assert env["JICOFO_ENABLE_AUTH"] == "1"
    assert env["ENABLE_AUTO_LOGIN"] == "0"


@pytest.mark.parametrize("action, verb", [("add", "adduser"), ("reset", "passwd"), ("remove", "deluser")])
def test_organizer_passwords_use_stdin_and_never_command_or_project(action, verb):
    service = make_service()
    password = "a-very-private-password"
    calls = []

    def sudo(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(exited=0, stdout="", stderr="")

    service.manage_organizer(SimpleNamespace(sudo=sudo), action=action, username="alice", password=password)
    command, kwargs = calls[0]
    assert f"{verb} alice@meet.jitsi" in command
    assert password not in command
    assert kwargs["pty"] is False
    assert kwargs["echo_stdin"] is False
    assert kwargs["hide"] is True
    assert kwargs["in_stream"] is False
    watchers = kwargs["watchers"]
    assert len(watchers) == (0 if action == "remove" else 2)
    if watchers:
        assert list(watchers[0].submit("unrelated output")) == []
        assert list(watchers[0].submit("Enter new password: ")) == [password + "\n"]
        assert list(watchers[1].submit("Retype new password: ")) == [password + "\n"]
    assert "stdbuf -o0 -e0" in command
    assert password not in repr(dataclass_to_dict(service))


def test_organizer_list_decodes_prosody_storage_names():
    service = make_service()
    conn = SimpleNamespace(sudo=lambda *args, **kwargs: SimpleNamespace(
        exited=0, stdout="bob.dat\nalice%5fadmin.dat\nignored.txt\n", stderr=""))
    assert service.list_organizers(conn) == ["alice_admin", "bob"]


@pytest.mark.parametrize("username", ["", "Alice", "-root", "alice@other", "x;id", "a\nb"])
def test_invalid_organizer_name_never_reaches_server(username):
    service = make_service()
    with pytest.raises(ValueError):
        service.manage_organizer(None, action="add", username=username, password="long-safe-password")


@pytest.mark.parametrize("password", ["short", "secret-password\n", "secret\rpassword", "secret-password\x00"])
def test_invalid_organizer_password_never_reaches_server(password):
    with pytest.raises(ValueError):
        make_service().manage_organizer(None, action="add", username="alice", password=password)


def test_failed_account_operation_does_not_expose_remote_password_echo():
    service = make_service()
    password = "private-password-123"
    conn = SimpleNamespace(sudo=lambda *args, **kwargs: SimpleNamespace(exited=1, stdout=password, stderr=password))
    with pytest.raises(RuntimeError) as error:
        service.manage_organizer(conn, action="add", username="alice", password=password)
    assert password not in str(error.value)


def test_apply_organizer_access_reconciles_old_deployment_without_changing_credentials_or_path():
    service = make_service()
    original = service.target_path, service.jvb_password, service.jicofo_password
    calls = []
    service.exec.docker_restart = lambda *args, **kwargs: calls.append((args, kwargs)) or ""
    service._wait_for_organizer_access = lambda conn: calls.append("verified")
    service.apply_organizer_access(SimpleNamespace(host="192.0.2.1"), public_url="https://meet.example.org")
    config = yaml.safe_load(service.exec.files[f"{service.target_path}/docker-compose.yaml"])
    assert config["services"]["jicofo"]["environment"]["JICOFO_ENABLE_AUTH"] == "1"
    assert (service.target_path, service.jvb_password, service.jicofo_password) == original
    assert calls[0][1] == {"force_recreate": True}
    assert calls[1] == "verified"
    assert config["services"]["app"]["environment"]["PUBLIC_URL"] == "https://meet.example.org"
    assert service.exec.down == []


def test_account_command_returns_redacted_stdout_and_stderr_on_failure():
    service = make_service()
    password = "secret-password-123"
    conn = SimpleNamespace(sudo=lambda *args, **kwargs: SimpleNamespace(
        exited=1, stdout="could not set " + password, stderr="\x1b[31madmin socket unavailable\x1b[0m"))
    with pytest.raises(RuntimeError) as error:
        service.manage_organizer(conn, action="add", username="alice", password=password)
    assert password not in str(error.value)
    assert "[redacted]" in str(error.value)
    assert "exit 1" in str(error.value)
    assert "admin socket unavailable" in str(error.value)
    assert "\x1b" not in str(error.value)


def test_account_password_waits_for_sudo_and_prosody_prompts(tmp_path):
    """Exercise the actual Invoke input machinery, including a sudo prompt."""
    import sys
    import shlex
    from invoke import Context, Responder

    helper = tmp_path / "prompt_sequence.py"
    helper.write_text(
        "import sys\n"
        "sys.stderr.write('[sudo] password: '); sys.stderr.flush()\n"
        "assert sys.stdin.readline().strip() == 'sudo-only'\n"
        "sys.stdout.write('Enter new password: '); sys.stdout.flush()\n"
        "assert sys.stdin.readline().strip() == 'organizer-only-123'\n"
        "sys.stdout.write('Retype new password: '); sys.stdout.flush()\n"
        "assert sys.stdin.readline().strip() == 'organizer-only-123'\n"
        "print('account created')\n"
    )

    def sudo(command, **kwargs):
        kwargs["watchers"] = [Responder(pattern=r"\[sudo\] password: ", response="sudo-only\n")] + kwargs["watchers"]
        return Context().run(f"{shlex.quote(sys.executable)} -u {shlex.quote(str(helper))}", **kwargs)

    service = make_service()
    service.manage_organizer(SimpleNamespace(sudo=sudo), action="add",
                             username="alice", password="organizer-only-123")


def test_organizer_policy_uses_server_side_waiting_room_modules():
    _, config, _, _ = make_service()._configuration(SimpleNamespace(host="192.0.2.1"))
    env = config["services"]["prosody"]["environment"]
    assert env["ENABLE_LOBBY"] == "1"
    assert env["XMPP_MODULES"] == "persistent_lobby"
    assert env["XMPP_MUC_MODULES"] == "muc_wait_for_host"


def test_apply_cannot_succeed_when_runtime_policy_is_missing():
    service = make_service()
    service._organizer_access_ready = lambda conn: False
    with pytest.raises(RuntimeError, match="could not be verified"):
        service._wait_for_organizer_access(None, attempts=1)


@pytest.mark.parametrize("main_auth, enabled, expected", [
    ("internal_hashed", "true", True), ("jitsi-anonymous", "true", False),
    ("internal_hashed", "false", False),
])
def test_runtime_policy_verifier_checks_main_domain_and_jicofo(tmp_path, main_auth, enabled, expected):
    import shlex
    import subprocess
    files = {
        "/config/conf.d/jitsi-meet.cfg.lua": (
            f'VirtualHost "meet.jitsi"\n authentication = "{main_auth}"\n'
            'modules_enabled = { "persistent_lobby"; }\n'
            'VirtualHost "auth.meet.jitsi"\n authentication = "internal_hashed"\n'
            'Component "muc.meet.jitsi" "muc"\n modules_enabled = { "muc_wait_for_host"; }\n'
        ),
        "/config/jicofo.conf": f'jicofo {{\n authentication {{\n enabled = {enabled}\n type = XMPP\n }}\n}}',
    }

    def sudo(command, **kwargs):
        wrapper = shlex.split(command)
        assert wrapper[:2] == ["sh", "-c"]
        assert len(wrapper) == 3
        parts = shlex.split(wrapper[2])
        results = []
        while parts:
            split = parts.index("&&") if "&&" in parts else len(parts)
            chunk, parts = parts[:split], parts[split + 1:]
            assert chunk[:2] == ["docker", "exec"]
            path = tmp_path / ("prosody.cfg" if "prosody" in chunk[2] else "jicofo.conf")
            path.write_text(files[chunk[-1]])
            results.append(subprocess.run(["awk", chunk[-2], str(path)], capture_output=True).returncode)
        return SimpleNamespace(exited=0 if all(code == 0 for code in results) else 1)

    assert make_service()._organizer_access_ready(SimpleNamespace(sudo=sudo)) is expected


def test_apply_reports_failed_recreation_without_claiming_verified_policy():
    service = make_service()
    service.exec.docker_restart = lambda *args, **kwargs: None
    verified = []
    service._wait_for_organizer_access = lambda conn: verified.append(True)
    with pytest.raises(RuntimeError, match="Could not recreate"):
        service.apply_organizer_access(SimpleNamespace(host="192.0.2.1"))
    assert not verified
