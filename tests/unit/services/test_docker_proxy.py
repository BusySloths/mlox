from types import SimpleNamespace
import shlex
import shutil
import subprocess

import pytest
import yaml

from mlox.services.docker_proxy.docker import DockerProxyService
from mlox.utils import dataclass_to_dict, dict_to_dataclass


class Executor:
    def __init__(self):
        self.files = {}
        self.permissions = {}
        self.commands = []
        self.down = []
        self.fail = False

    def fs_create_dir(self, conn, path):
        pass

    def fs_set_permissions(self, conn, path, mode):
        self.permissions[path] = mode

    def fs_write_file(self, conn, path, content):
        self.files[path] = content

    def execute(self, conn, command, **kwargs):
        self.commands.append(command)
        if self.fail:
            return None
        _, _, src, dst = shlex.split(command)
        self.files[dst] = self.files.pop(src)
        return ''

    def docker_down(self, conn, compose, env, remove_volumes=False):
        self.down.append(remove_volumes)


def proxy():
    service = DockerProxyService(name='docker-proxy', service_config_id='docker-proxy-1-docker', template='docker_proxy/mlox.docker_proxy.yaml', target_path='/home/mlox/proxy')
    service.exec = Executor()
    service.setup(None)
    return service


def dynamic(service):
    return yaml.safe_load(service.exec.files[f'{service.target_path}/dynamic/routes.yaml'])


def test_setup_preserves_apps_and_owns_only_standard_ingress_ports():
    service = proxy()
    compose = yaml.safe_load(service.exec.files[f'{service.target_path}/docker-compose.yaml'])
    traefik = compose['services']['traefik']
    assert traefik['ports'] == ['80:80', '443:443']
    assert all('docker.sock' not in entry for entry in traefik['volumes'])
    assert 'host.docker.internal:host-gateway' in traefik['extra_hosts']
    service.teardown(None)
    assert service.exec.down == [False]


def test_compose_configuration_is_valid(tmp_path):
    if not shutil.which('docker'):
        pytest.skip('Docker Compose is not installed')
    service = proxy()
    compose = tmp_path / 'compose.yaml'
    compose.write_text(service.exec.files[f'{service.target_path}/docker-compose.yaml'])
    result = subprocess.run(['docker', 'compose', '-f', str(compose), 'config', '--quiet'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_add_remove_routes_is_atomic_and_per_route_tls():
    service = proxy()
    service.add_route(None, hostname='Notes.Example.org', backend='https://host.docker.internal:5230', tls_mode='letsencrypt', insecure_backend=True, backend_host='192.0.2.1')
    service.add_route(None, hostname='wiki.example.org', backend='http://host.docker.internal:3000')
    config = dynamic(service)
    assert len(config['http']['routers']) == 2
    router = next(r for r in config['http']['routers'].values() if 'notes.example.org' in r['rule'])
    assert router['tls']['certResolver'] == 'letsencrypt'
    assert len(config['http']['serversTransports']) == 1
    assert next(iter(config['http']['serversTransports'].values()))['insecureSkipVerify'] is True
    assert next(iter(config['http']['middlewares'].values()))['headers']['customRequestHeaders']['Host'] == '192.0.2.1'
    service.remove_route(None, hostname='notes.example.org')
    assert list(service.routes) == ['wiki.example.org']
    assert len(dynamic(service)['http']['routers']) == 1
    assert all(command.startswith('mv -f ') for command in service.exec.commands)


def test_invalid_and_failed_updates_preserve_previous_routes():
    service = proxy()
    service.add_route(None, hostname='wiki.example.org', backend='http://host.docker.internal:3000')
    previous = service.exec.files[f'{service.target_path}/dynamic/routes.yaml']
    with pytest.raises(ValueError):
        service.add_route(None, hostname='bad host', backend='http://host.docker.internal:3000')
    with pytest.raises(ValueError, match='already exists'):
        service.add_route(None, hostname='wiki.example.org', backend='http://host.docker.internal:3000')
    service.exec.fail = True
    with pytest.raises(RuntimeError):
        service.remove_route(None, hostname='wiki.example.org')
    assert list(service.routes) == ['wiki.example.org']
    assert service.exec.files[f'{service.target_path}/dynamic/routes.yaml'] == previous


@pytest.mark.parametrize('url', ['https://localhost:443', 'http://127.0.0.1:80', 'http://user:pw@example.com:80', 'file:///etc/passwd', 'http://host.docker.internal:80/path', 'http://host.docker.internal'])
def test_rejects_ambiguous_or_invalid_backend(url):
    service = proxy()
    with pytest.raises(ValueError):
        service.add_route(None, hostname='wiki.example.org', backend=url)


def test_project_round_trip_keeps_route_and_existing_runtime_names():
    service = proxy()
    service.add_route(None, hostname='wiki.example.org', backend='http://host.docker.internal:3000')
    service.exec = DockerProxyService.__dataclass_fields__['exec'].default_factory()
    restored = dict_to_dataclass(dataclass_to_dict(service))
    assert restored.routes == service.routes
    assert restored.target_path == service.target_path
    assert restored.compose_service_names == service.compose_service_names


def test_proxy_capability_lists_linked_services_without_exposing_mutable_state():
    from mlox.service import AbstractProxyService, ServiceCapability

    service = proxy()
    assert isinstance(service, AbstractProxyService)
    assert ServiceCapability.PROXY in service.capabilities
    service.add_route(None, hostname='wiki.example.org', backend='http://host.docker.internal:3000', service_uuid='wiki-uuid')
    assert service.list_relayed_services() == {'wiki-uuid'}
    routes = service.list_routes()
    routes['wiki.example.org']['backend'] = 'changed'
    assert service.routes['wiki.example.org']['backend'] != 'changed'


def test_proxy_template_has_semver_and_preserves_legacy_lookup():
    from mlox.config import load_service_config_by_id

    old = load_service_config_by_id('docker-proxy-1-docker')
    new = load_service_config_by_id('docker-proxy-1.0.0-docker')
    assert old and new and old.id == new.id == 'docker-proxy-1.0.0-docker'
    assert new.version == '1.0.0'
    assert new.name == 'Traefik Gateway'
    assert 'proxy' in new.service_capabilities()


def test_workspace_links_routes_to_existing_service():
    from contextlib import nullcontext
    from mlox.application.use_cases.docker_proxy import add_route

    service = proxy()
    service.state = 'running'
    bundle = SimpleNamespace(server=SimpleNamespace(get_server_connection=lambda: nullcontext(None)))
    infra = SimpleNamespace(get_service=lambda name: service, get_bundle_by_service=lambda item: bundle,
                            get_service_by_uuid=lambda uuid: object() if uuid == 'app-id' else None)
    project = SimpleNamespace(infrastructure=infra)
    result = add_route(project, name='docker-proxy', hostname='wiki.example.org',
                       backend='http://host.docker.internal:3000', service_uuid='app-id')
    assert result.success
    assert service.list_routes()['wiki.example.org']['service_uuid'] == 'app-id'
    bad = add_route(project, name='docker-proxy', hostname='bad.example.org',
                    backend='http://host.docker.internal:3000', service_uuid='missing')
    assert not bad.success and 'bad.example.org' not in service.routes


def test_managed_certificate_is_validated_before_route_mutation(monkeypatch):
    service = proxy()
    monkeypatch.setattr(service, '_tls_secret', lambda route, host: ('certificate', 'private-key'))
    service.add_route(None, hostname='wiki.example.org', backend='http://host.docker.internal:3000', tls_mode='managed', tls_secret_manager_uuid='manager', tls_secret_name='cert')
    config = dynamic(service)
    assert len(config['tls']['certificates']) == 1
    assert 'private-key' not in str(config)
    assert 'private-key' not in str(service.routes)
    assert '600' in service.exec.permissions.values()


def test_failed_project_commit_restores_runtime_routes():
    from contextlib import nullcontext
    from mlox.application.result import OperationResult
    from mlox.project.workspace import ProjectWorkspace

    service = proxy()
    service.state = 'running'
    bundle = SimpleNamespace(server=SimpleNamespace(get_server_connection=lambda: nullcontext(None)))
    infra = SimpleNamespace(get_service=lambda name: service, get_bundle_by_service=lambda candidate: bundle)
    workspace = object.__new__(ProjectWorkspace)
    workspace._state = SimpleNamespace(infrastructure=infra)

    def fail_commit(operation):
        result = operation()
        assert result.success
        return OperationResult(False, 1, 'Project save failed')

    workspace._mutate = fail_commit
    result = workspace.add_proxy_route(name='docker-proxy', hostname='wiki.example.org', backend='http://host.docker.internal:3000')
    assert not result.success
    assert service.routes == {}
    assert dynamic(service)['http']['routers'] == {}


def test_managed_certificate_secret_is_validated(monkeypatch):
    from tests.unit.services.test_mlflow_gateway_k3s_managed_tls import _tls_material
    from mlox.service import AbstractSecretManagerService, ServiceCapability

    material = _tls_material('wiki.example.org')

    class Provider(AbstractSecretManagerService):
        uuid = 'manager'
        capabilities = {ServiceCapability.SECRET_MANAGER}
        def get_secret_manager(self, infra):
            return SimpleNamespace(load_secret=lambda name: material)

    service = proxy()
    monkeypatch.setattr(service, 'get_dependent_service', lambda *args, **kwargs: Provider())
    service.add_route(None, hostname='wiki.example.org', backend='http://host.docker.internal:3000', tls_mode='managed', tls_secret_manager_uuid='manager', tls_secret_name='certificate')
    assert dynamic(service)['tls']['certificates']
    material['tls.hostname'] = 'other.example.org'
    with pytest.raises(ValueError, match='hostname'):
        service.add_route(None, hostname='second.example.org', backend='http://host.docker.internal:3001', tls_mode='managed', tls_secret_manager_uuid='manager', tls_secret_name='certificate')
    assert list(service.routes) == ['wiki.example.org']


def test_ingress_preflight_reports_existing_docker_owner_without_starting():
    service = proxy()
    calls = []
    def execute(conn, command, **kwargs):
        calls.append(command)
        if command.startswith('ss '):
            return 'LISTEN 0 4096 [::]:80 [::]:* users:(("docker-proxy",pid=42,fd=4))'
        if command.startswith('docker ps '):
            return 'traefik_reverse_proxy_memos|0.0.0.0:80->80/tcp, [::]:80->80/tcp'
        raise AssertionError(command)
    service.exec.execute = execute
    service.exec.docker_up = lambda *args, **kwargs: pytest.fail('Must not start while port is in use')
    with pytest.raises(RuntimeError, match='80.*traefik_reverse_proxy_memos') as error:
        service.spin_up(None)
    assert "No existing service was stopped" in str(error.value)
    assert service.exec.down == []
    assert len(calls) == 2


def test_ingress_preflight_reports_non_docker_listener():
    service = proxy()
    service.exec.execute = lambda conn, command, **kwargs: (
        'LISTEN 0 128 0.0.0.0:443 0.0.0.0:* users:(("nginx",pid=7,fd=6))'
        if command.startswith('ss ') else ''
    )
    with pytest.raises(RuntimeError, match='443.*nginx'):
        service._check_ingress_ports(None)


def test_ingress_preflight_detects_docker_publish_without_listening_process():
    service = proxy()
    service.exec.execute = lambda conn, command, **kwargs: (
        '' if command.startswith('ss ') else 'mlox-app-proxy-5230|0.0.0.0:80->80/tcp'
    )
    with pytest.raises(RuntimeError, match='80.*mlox-app-proxy-5230'):
        service._check_ingress_ports(None)


def test_ingress_preflight_allows_existing_proxy_to_restart():
    service = proxy()
    own = service.compose_service_names['Traefik']
    service.exec.execute = lambda conn, command, **kwargs: (
        'LISTEN 0 4096 0.0.0.0:80 0.0.0.0:*\nLISTEN 0 4096 [::]:443 [::]:*'
        if command.startswith('ss ') else f'{own}|0.0.0.0:80->80/tcp, [::]:443->443/tcp'
    )
    service._check_ingress_ports(None)


def test_ingress_preflight_falls_back_to_docker_when_ss_unavailable():
    service = proxy()
    service.exec.execute = lambda conn, command, **kwargs: None
    service._check_ingress_ports(None)


def test_gateway_starts_when_ports_are_free():
    service = proxy()
    service.exec.execute = lambda conn, command, **kwargs: ''
    calls = []
    service.exec.docker_up = lambda *args: calls.append(args) or 'started'
    assert service.spin_up(None)
    assert calls and service.state == 'running'


def test_gateway_rechecks_ports_after_raced_docker_bind_failure():
    service = proxy()
    checks = []
    def execute(conn, command, **kwargs):
        if command.startswith('ss '):
            checks.append(command)
            return '' if len(checks) == 1 else 'LISTEN 0 128 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=7,fd=6))'
        return ''
    service.exec.execute = execute
    service.exec.docker_up = lambda *args: (_ for _ in ()).throw(RuntimeError('port is already allocated'))
    with pytest.raises(RuntimeError, match='80.*nginx'):
        service.spin_up(None)
    assert len(checks) == 2


def test_route_can_use_selected_app_endpoint_and_keep_tls_verification():
    from contextlib import nullcontext
    from mlox.application.use_cases.docker_proxy import add_route
    from mlox.service import AbstractAppService

    class App(AbstractAppService):
        uuid = 'app-id'
        service_url = 'https://192.0.2.1:5230/'

    app = App()
    service = proxy()
    service.state = 'running'
    server = SimpleNamespace(ip='192.0.2.1', get_server_connection=lambda: nullcontext(None))
    bundle = SimpleNamespace(server=server)
    infra = SimpleNamespace(get_service=lambda name: service, get_bundle_by_service=lambda item: bundle,
                            get_service_by_uuid=lambda uuid: app if uuid == 'app-id' else None)
    result = add_route(SimpleNamespace(infrastructure=infra), name='docker-proxy', hostname='notes.example.org', service_uuid='app-id')
    assert result.success
    route = service.routes['notes.example.org']
    assert route['backend'] == 'https://host.docker.internal:5230'
    assert route['backend_host'] == '192.0.2.1'
    assert route['insecure_backend'] is False


def test_route_requires_endpoint_if_selected_app_cannot_supply_one():
    from contextlib import nullcontext
    from mlox.application.use_cases.docker_proxy import add_route
    from mlox.service import AbstractAppService

    app = AbstractAppService()
    service = proxy()
    service.state = 'running'
    bundle = SimpleNamespace(server=SimpleNamespace(ip='192.0.2.1', get_server_connection=lambda: nullcontext(None)))
    infra = SimpleNamespace(get_service=lambda name: service, get_bundle_by_service=lambda item: bundle,
                            get_service_by_uuid=lambda uuid: app)
    result = add_route(SimpleNamespace(infrastructure=infra), name='docker-proxy', hostname='notes.example.org', service_uuid='app-id')
    assert not result.success
    assert 'supply a backend URL' in result.message
    assert not service.routes


def test_gateway_restart_recreates_process_and_preserves_acme_mount():
    service = proxy()
    service.exec.execute = lambda *args, **kwargs: ''
    calls = []
    service.exec.docker_restart = lambda *args, **kwargs: calls.append((args, kwargs)) or ''
    original = dict(service.exec.files)
    assert service.restart(None) is True
    assert calls == [((None, f'{service.target_path}/docker-compose.yaml',
                      f'{service.target_path}/service.env'), {'force_recreate': True})]
    assert service.exec.files == original
    assert service.exec.down == []
    assert service.state == 'starting'


def test_gateway_restart_failure_is_reported():
    service = proxy()
    service.exec.execute = lambda *args, **kwargs: ''
    service.exec.docker_restart = lambda *args, **kwargs: None
    with pytest.raises(RuntimeError, match='Could not restart'):
        service.restart(None)


def test_certificate_retry_changes_only_selected_route_and_keeps_storage():
    service = proxy()
    service.add_route(None, hostname='meet.example.org', backend='https://192.0.2.1:8441',
                      tls_mode='letsencrypt', insecure_backend=True, backend_host='192.0.2.1')
    service.add_route(None, hostname='other.example.org', backend='http://192.0.2.2:3000',
                      tls_mode='letsencrypt')
    before = dynamic(service)
    files = set(service.exec.files)
    other = dict(service.routes['other.example.org'])
    service.retry_certificate(None, hostname='meet.example.org')
    after = dynamic(service)
    old_other = next(k for k, r in before['http']['routers'].items() if 'other.example.org' in r['rule'])
    assert after['http']['routers'][old_other] == before['http']['routers'][old_other]
    assert service.routes['other.example.org'] == other
    assert len(after['http']['routers']) == 2
    assert after != before
    assert set(service.exec.files) == files  # No ACME storage writes or new files.
    assert not service.exec.down
    retry = service.routes['meet.example.org']['certificate_retry']
    service.retry_certificate(None, hostname='meet.example.org')
    assert service.routes['meet.example.org']['certificate_retry'] != retry


@pytest.mark.parametrize('mode', ['self-signed', 'managed'])
def test_certificate_retry_rejects_non_acme_routes(mode):
    service = proxy()
    service.routes['meet.example.org'] = {'tls_mode': mode}
    before = dict(service.exec.files)
    with pytest.raises(ValueError, match="Let's Encrypt"):
        service.retry_certificate(None, hostname='meet.example.org')
    assert service.exec.files == before


def test_certificate_retry_failure_keeps_route_state():
    service = proxy()
    with pytest.raises(ValueError, match='No route'):
        service.retry_certificate(None, hostname='missing.example.org')
    service.add_route(None, hostname='meet.example.org', backend='http://192.0.2.1:80',
                      tls_mode='letsencrypt')
    previous = dict(service.routes['meet.example.org'])
    service.exec.fail = True
    with pytest.raises(RuntimeError, match='Could not apply'):
        service.retry_certificate(None, hostname='meet.example.org')
    assert service.routes['meet.example.org'] == previous


def test_workspace_retry_restores_route_configuration_if_project_save_fails():
    from contextlib import nullcontext
    from mlox.application.result import OperationResult
    from mlox.project.workspace import ProjectWorkspace

    service = proxy()
    service.state = 'running'
    service.add_route(None, hostname='meet.example.org', backend='http://192.0.2.1:80',
                      tls_mode='letsencrypt')
    previous = dict(service.routes['meet.example.org'])
    before = dynamic(service)
    bundle = SimpleNamespace(server=SimpleNamespace(get_server_connection=lambda: nullcontext(None)))
    infra = SimpleNamespace(get_service=lambda name: service, get_bundle_by_service=lambda candidate: bundle)
    workspace = object.__new__(ProjectWorkspace)
    workspace._state = SimpleNamespace(infrastructure=infra)

    def fail_commit(operation):
        result = operation()
        assert result.success
        assert 'requested' in result.message
        return OperationResult(False, 1, 'Project save failed')

    workspace._mutate = fail_commit
    result = workspace.retry_proxy_certificate(name='docker-proxy', hostname='meet.example.org')
    assert not result.success
    assert service.routes['meet.example.org'] == previous
    assert dynamic(service) == before


def test_gateway_emits_operational_and_request_logs_to_docker():
    service = proxy()
    compose = yaml.safe_load(service.exec.files[f'{service.target_path}/docker-compose.yaml'])
    command = compose['services']['traefik']['command']
    assert '--log.level=INFO' in command
    assert '--log.format=json' in command
    assert '--accesslog=true' in command
    assert '--accesslog.format=json' in command
    assert not any('filepath' in option for option in command)
    assert service.log_labels() == ['Traefik']
