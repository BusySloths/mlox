from __future__ import annotations

import json
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from urllib.error import HTTPError

from mlox.service import AbstractSecretManagerService, ServiceCapability
from mlox.services.airflow.docker import AirflowDockerService
from mlox.services.influx.docker import InfluxDockerService
from mlox.services.kafka.docker import KafkaDockerService, _generate_cluster_id
from mlox.services.litellm.docker import LiteLLMDockerService
from mlox.services.milvus.docker import MilvusDockerService, _generate_htpasswd_sha1
from mlox.services.minio.docker import MinioDockerService
from mlox.services.mlflow import artifacts as mlflow_artifacts
from mlox.services.mlflow.docker import MLFlowDockerService
from mlox.services.mlflow_gateway.docker import MLFlowGatewayDockerService
from mlox.services.mlflow_mlserver.docker import MLFlowMLServerDockerService
from mlox.services.openbao.client import OpenBaoSecretManager
from mlox.services.openbao.docker import OpenBaoDockerService
from mlox.services.ollama.docker import OllamaDockerService
from mlox.services.otel.docker import OtelDockerService
from mlox.services.postgres.docker import PostgresDockerService
from mlox.services.redis.docker import RedisDockerService
from mlox.services.registry.docker import RegistryDockerService
from mlox.services.tsm.service import TSMService


BASE = {
    "name": "svc",
    "service_config_id": "cfg",
    "template": "airflow/docker-compose-airflow-3.1.3.yaml",
    "target_path": "/tmp/stack",
}


class FakeExec:
    def __init__(self):
        self.calls = []
        self.files = {}
        self.appended = {}
        self.service_states = {}
        self.all_states = {}
        self.execute_result = "200"
        self.history = [{"action": "boot", "status": "ok"}]
        self.user_id = 1000

    def _record(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))

    def fs_create_dir(self, conn, path):
        self._record("fs_create_dir", path)

    def fs_copy(self, conn, src, dst):
        self._record("fs_copy", src, dst)

    def fs_copy_remote_file(self, conn, src, dst):
        self._record("fs_copy_remote_file", src, dst)

    def tls_setup(self, conn, host, path, **kwargs):
        self._record("tls_setup", host, path, **kwargs)

    def tls_setup_no_config(self, conn, host, path):
        self._record("tls_setup_no_config", host, path)

    def fs_read_file(self, conn, path, format=None):
        self._record("fs_read_file", path, format)
        return self.files.get(path, "CERT")

    def fs_append_line(self, conn, path, line):
        self._record("fs_append_line", path, line)
        self.appended.setdefault(path, []).append(line)

    def fs_create_empty_file(self, conn, path):
        self._record("fs_create_empty_file", path)

    def fs_write_file(self, conn, path, content):
        self._record("fs_write_file", path)
        self.files[path] = content

    def fs_find_and_replace(self, conn, path, old, new):
        self._record("fs_find_and_replace", path, old, new)

    def fs_concatenate_files(self, conn, srcs, dst):
        self._record("fs_concatenate_files", tuple(srcs), dst)

    def fs_set_permissions(self, conn, path, mode, **kwargs):
        self._record("fs_set_permissions", path, mode, kwargs)

    def fs_touch(self, conn, path):
        self._record("fs_touch", path)

    def fs_delete_dir(self, conn, path):
        self._record("fs_delete_dir", path)

    def docker_up(self, conn, compose_path, env_path):
        self._record("docker_up", compose_path, env_path)

    def docker_restart(self, conn, compose_path, env_path, **kwargs):
        self._record("docker_restart", compose_path, env_path, **kwargs)
        return "recreated"

    def docker_down(self, conn, *args, **kwargs):
        self._record("docker_down", *args, **kwargs)

    def docker_service_state(self, conn, service_name):
        self._record("docker_service_state", service_name)
        return self.service_states.get(service_name, "stopped")

    def docker_all_service_states(self, conn):
        self._record("docker_all_service_states")
        return self.all_states

    def sys_user_id(self, conn):
        self._record("sys_user_id")
        return self.user_id

    def execute(self, conn, command, *, group, description="", **kwargs):
        self._record("execute", command, group, description, kwargs)
        return self.execute_result


@pytest.fixture
def conn():
    return SimpleNamespace(host="example.test")


def _set_exec(service, fake_exec: FakeExec):
    service.exec = fake_exec
    return service


def test_redis_setup_check_and_secrets(conn):
    service = _set_exec(
        RedisDockerService(**BASE, pw="redis-pass", port="6379"),
        FakeExec(),
    )

    service.setup(conn)
    assert service.service_ports["Redis"] == 6379
    assert service.service_urls["Redis"] == "https://example.test:6379"

    service.exec.service_states["redis"] = "running"
    assert service.check(conn) == {"status": "running"}

    secrets = service.get_secrets()["redis_connection"]
    assert secrets["password"] == "redis-pass"
    assert secrets["connection_url"].startswith("rediss://")


def test_postgres_setup_and_secrets_dsn(conn):
    service = _set_exec(
        PostgresDockerService(**BASE, user="pg", pw="pw", db="db", port="5432"),
        FakeExec(),
    )

    service.setup(conn)
    service.exec.service_states["postgres"] = "running"
    assert service.check(conn) == {"status": "running"}

    dsn = service.get_secrets()["postgres_connection"]["dsn"]
    assert dsn == "postgresql://pg:pw@example.test:5432/db"


def test_influx_setup_and_check(conn):
    service = _set_exec(
        InfluxDockerService(**BASE, user="inf", pw="pw", port="8086", token="tok"),
        FakeExec(),
    )

    service.setup(conn)
    assert service.service_urls["InfluxDB"] == "https://example.test:8086"
    assert service.exec.files["/tmp/stack/.influxdb3-admin-token.json"] == json.dumps(
        {
            "token": "tok",
            "name": "mlox-admin",
            "description": "MLOX-managed InfluxDB 3 Core admin token",
        }
    )
    assert service.check(conn) == {"status": "stopped", "docker_state": "stopped"}
    assert ServiceCapability.HEALTH in service.capabilities
    health = service.get_health(conn)
    assert health["status"] == "stopped"
    assert health["healthy"] is False
    assert health["health_url"] == "https://example.test:8086/health"
    assert service.get_secrets() == {
        "influx_connection": {
            "token": "tok",
            "certificate": "CERT",
            "port": "8086",
            "url": "https://example.test:8086",
            "ip": "example.test",
            "database": "telemetry",
        }
    }


def test_minio_check_running_and_stopped(conn):
    service = _set_exec(
        MinioDockerService(
            **BASE,
            root_user="minio",
            root_password="secret",
            api_port="9000",
            console_port="9001",
        ),
        FakeExec(),
    )

    service.setup(conn)
    service.exec.all_states = {"proj_minio_1": {"Status": "running"}}
    assert any(
        name == "tls_setup" and kwargs == {"days": 3650, "private_key_mode": "600"}
        for name, _, kwargs in service.exec.calls
    )
    assert any(
        name == "fs_copy"
        and Path(args[0]).name == "Dockerfile"
        and Path(args[0]).is_file()
        and args[1] == "/tmp/stack/minio-build/Dockerfile"
        for name, args, _ in service.exec.calls
    )
    assert service.check(conn) == {"status": "running"}

    service.exec.all_states = {"proj_other_1": {"Status": "running"}}
    assert service.check(conn) == {"status": "stopped"}


def test_kafka_setup_check_and_helpers(conn):
    cid = _generate_cluster_id()
    assert len(cid) >= 20
    assert "=" not in cid

    service = _set_exec(
        KafkaDockerService(**BASE, ssl_password="sslpw", ssl_port="9093"),
        FakeExec(),
    )

    service.setup(conn)
    assert service.service_url == "ssl://example.test:9093"

    service.exec.all_states = {"kafka": {"Status": "running", "Health": {"Status": "healthy"}}}
    assert service.check(conn)["status"] == "running"

    service.exec.all_states = {}
    assert service.check(conn) == {"status": "stopped"}

    assert service.get_secrets() == {"kafka_ssl_credentials": {"password": "sslpw"}}


def test_registry_setup_check_and_htpasswd(conn):
    service = _set_exec(
        RegistryDockerService(**BASE, username="u", password="p", port="invalid"),
        FakeExec(),
    )

    service.setup(conn)
    assert service.service_ports["Registry"] == 5000
    service.exec.service_states["registry"] = "running"
    assert service.check(conn) == {"status": "running"}

    secret = service.get_secrets()["registry_credentials"]
    assert secret["username"] == "u"

    with pytest.raises(ValueError):
        RegistryDockerService._generate_htpasswd_entry("", "x")


def test_milvus_setup_and_hash_helper(conn):
    entry = _generate_htpasswd_sha1("alice", "pw")
    assert entry.startswith("alice:{SHA}")

    service = _set_exec(
        MilvusDockerService(
            **BASE,
            config="milvus/milvus.yaml",
            user="mu",
            pw="mpw",
            port="19530",
        ),
        FakeExec(),
    )
    service.setup(conn)

    assert service.service_url == "tcp://example.test:19530"
    assert any(
        name == "fs_copy"
        and Path(args[0]).name == "Dockerfile"
        and Path(args[0]).is_file()
        and args[1] == "/tmp/stack/minio-build/Dockerfile"
        for name, args, _ in service.exec.calls
    )
    assert service.get_secrets() == {
        "milvus_credentials": {"username": "mu", "password": "mpw"}
    }


def test_openbao_setup_spin_check_and_secret_manager(conn):
    service = _set_exec(
        OpenBaoDockerService(**BASE, port="8200", mount_path="kv"),
        FakeExec(),
    )
    service._bootstrap_openbao = lambda *_: setattr(service, "root_token", "root")
    service._configure_mlox_access = lambda *_: service._store_client_token_auth(
        {
            "client_token": "client",
            "accessor": "accessor",
            "lease_duration": 86400,
            "renewable": True,
        }
    )

    service.setup(conn)
    assert service.port == 8200
    assert service.service_url == "https://example.test:8200"
    assert ("fs_create_dir", ("/tmp/stack/data",), {}) in service.exec.calls
    assert ("fs_create_dir", ("/tmp/stack/logs",), {}) in service.exec.calls
    assert ("fs_create_dir", ("/tmp/stack/config",), {}) in service.exec.calls
    assert ("fs_set_permissions", ("/tmp/stack/data", "777", {}), {}) in service.exec.calls
    assert ("fs_set_permissions", ("/tmp/stack/logs", "777", {}), {}) in service.exec.calls
    assert ("tls_setup", ("example.test", "/tmp/stack"), {}) in service.exec.calls
    assert (
        "fs_set_permissions",
        ("/tmp/stack/cert.pem", "644", {}),
        {},
    ) in service.exec.calls
    assert (
        "fs_set_permissions",
        ("/tmp/stack/key.pem", "644", {}),
        {},
    ) in service.exec.calls
    env_lines = service.exec.appended["/tmp/stack/service.env"]
    assert not any(line.startswith("OPENBAO_ROOT_TOKEN=") for line in env_lines)

    config = service.exec.files["/tmp/stack/config/openbao.hcl"]
    assert 'storage "raft"' in config
    assert 'path = "/openbao/data"' in config
    assert 'listener "tcp"' in config
    assert 'api_addr = "https://example.test:8200"' in config
    assert 'cluster_addr = "http://openbao:8201"' in config
    assert "tls_disable = false" in config
    assert 'tls_cert_file = "/openbao/tls/cert.pem"' in config
    assert 'tls_key_file = "/openbao/tls/key.pem"' in config
    assert 'audit "file" "file"' in config
    assert 'file_path = "/openbao/logs/audit.log"' in config
    compose = Path("mlox/services/openbao/docker-compose-openbao.yaml").read_text()
    assert "server -dev" not in compose
    assert "dev-root-token" not in compose
    assert 'entrypoint: ["bao"]' in compose
    assert 'command: ["server", "-config=/openbao/config/openbao.hcl"]' in compose
    assert "./data:/openbao/data" in compose
    assert "./logs:/openbao/logs" in compose
    assert "./cert.pem:/openbao/tls/cert.pem:ro" in compose
    assert "./key.pem:/openbao/tls/key.pem:ro" in compose
    assert "./config/openbao.hcl:/openbao/config/openbao.hcl:ro" in compose
    assert "${OPENBAO_PORT}:8200" in compose
    assert "traefik" not in compose.lower()

    assert service.spin_up(conn) is True
    assert service.state == "running"
    assert service.root_token == "root"
    assert service.client_token == "client"
    service.unseal_keys = ["unseal-key"]
    access_secrets = service.get_secret_manager().get_access_secrets()
    assert access_secrets == {
        "address": "https://example.test:8200",
        "token": "client",
        "mount_path": "kv",
        "verify_tls": False,
    }
    execute_calls = [call for call in service.exec.calls if call[0] == "execute"]
    assert execute_calls
    assert execute_calls[-1][1][0].startswith("timeout 300s docker compose")
    assert "--force-recreate" in execute_calls[-1][1][0]

    service.exec.all_states = {service.compose_service_names["OpenBao"]: {"Status": "running"}}
    assert service.check(conn) == {"status": "running"}

    assert service.spin_down(conn) is True
    assert service.state == "stopped"

    infra = SimpleNamespace(
        get_bundle_by_service=lambda _: SimpleNamespace(server=SimpleNamespace(ip="10.0.0.7"))
    )
    sm = service.get_secret_manager(infra)
    assert isinstance(sm, OpenBaoSecretManager)
    assert sm.address == "https://10.0.0.7:8200"
    assert sm.token == "client"
    root_sm = service.get_root_secret_manager(infra)
    assert root_sm.token == "root"
    secrets = service.get_secrets()["openbao_client_credentials"]
    assert secrets["token"] == "client"
    assert "root_token" not in secrets

    root_only_service = _set_exec(
        OpenBaoDockerService(
            **BASE, port="8200", mount_path="kv", root_token="root-only"
        ),
        FakeExec(),
    )
    root_only_service.service_url = "https://example.test:8200"
    with pytest.raises(ValueError, match="client token"):
        root_only_service.get_secret_manager()


def test_openbao_configure_mlox_access(conn, monkeypatch):
    service = _set_exec(
        OpenBaoDockerService(**BASE, port="8200", mount_path="kv", root_token="root"),
        FakeExec(),
    )
    service.service_url = "https://example.test:8200"
    calls = []

    def record(name):
        def inner(*args, **kwargs):
            calls.append((name, args, kwargs))
            if name == "lookup_token":
                raise RuntimeError("missing token")
            if name == "create_token":
                return {
                    "client_token": "scoped",
                    "accessor": "acc",
                    "lease_duration": 86400,
                    "renewable": True,
                }
            return {}

        return inner

    monkeypatch.setattr(OpenBaoSecretManager, "ensure_kv_v2", record("ensure_kv_v2"))
    monkeypatch.setattr(OpenBaoSecretManager, "write_policy", record("policy"))
    monkeypatch.setattr(
        OpenBaoSecretManager, "ensure_userpass_auth", record("userpass")
    )
    monkeypatch.setattr(
        OpenBaoSecretManager, "create_or_update_userpass_user", record("user")
    )
    monkeypatch.setattr(OpenBaoSecretManager, "lookup_token", record("lookup_token"))
    monkeypatch.setattr(OpenBaoSecretManager, "create_token", record("create_token"))

    service._configure_mlox_access(conn)

    assert service.admin_password
    assert service.client_token == "scoped"
    assert service.client_token_accessor == "acc"
    assert service.client_token_lease_duration == 86400
    assert any(call[0] == "ensure_kv_v2" and call[1][1:] == ("kv",) for call in calls)
    assert not any(call[0] == "audit" for call in calls)
    assert any(call[0] == "user" for call in calls)
    assert any(call[0] == "policy" for call in calls)


def test_openbao_create_keyfile_secret_manager_uses_fresh_scoped_token(monkeypatch):
    service = OpenBaoDockerService(
        **BASE,
        port="8200",
        mount_path="kv",
        root_token="root",
        kv_policy_name="mlox-kv",
    )
    service.service_url = "https://example.test:8200"
    calls = []

    root_manager = OpenBaoSecretManager(
        address="https://example.test:8200",
        token="root",
        mount_path="kv",
        verify_tls=False,
        unseal_keys=["unseal"],
    )

    def create_token(*args, **kwargs):
        calls.append((args, kwargs))
        return {
            "client_token": "keyfile-token",
            "accessor": "keyfile-accessor",
            "lease_duration": 3600,
            "renewable": True,
        }

    monkeypatch.setattr(root_manager, "create_token", create_token)
    monkeypatch.setattr(service, "get_root_secret_manager", lambda *_: root_manager)

    keyfile_manager = service.create_keyfile_secret_manager(
        period="1h",
        application_name="demo-app.json",
    )

    assert keyfile_manager.address == "https://example.test:8200"
    assert keyfile_manager.token == "keyfile-token"
    assert keyfile_manager.mount_path == "kv"
    assert keyfile_manager.get_access_secrets() == {
        "address": "https://example.test:8200",
        "token": "keyfile-token",
        "mount_path": "kv",
        "verify_tls": False,
    }
    assert calls == [
        (
            (),
            {
                "policies": ["mlox-kv"],
                "renewable": True,
                "period": "1h",
                "metadata": {
                    "managed_by": "mlox",
                    "service_uuid": service.uuid,
                    "purpose": "mlox-secret-manager-keyfile",
                    "application_name": "demo-app",
                },
            },
        )
    ]
    assert service.application_credentials["demo-app"]["accessor"] == "keyfile-accessor"
    assert service.application_credentials["demo-app"]["lease_duration"] == 3600
    assert service.application_credentials["demo-app"]["period"] == "1h"

    def renew_accessor(accessor, increment=None):
        assert accessor == "keyfile-accessor"
        assert increment is None
        return {"lease_duration": 7200, "renewable": True}

    revoked = []
    monkeypatch.setattr(root_manager, "renew_accessor", renew_accessor)
    monkeypatch.setattr(root_manager, "revoke_accessor", lambda accessor: revoked.append(accessor))

    service.renew_application_credential("demo-app")
    assert service.application_credentials["demo-app"]["lease_duration"] == 7200
    service.revoke_application_credential("demo-app")
    assert revoked == ["keyfile-accessor"]
    assert "demo-app" not in service.application_credentials

    credential = service.create_application_credential("demo-app", period="2160h")
    assert credential["application_name"] == "demo-app"
    assert credential["accessor"] == "keyfile-accessor"
    assert credential["period"] == "2160h"


def test_openbao_ten_year_credential_preserves_previous_token_on_short_grant(monkeypatch):
    from mlox.services.openbao.client import TEN_YEAR_SECONDS

    service = OpenBaoDockerService(**BASE, port="8200", root_token="root")
    service.application_credentials["airflow"] = {"accessor": "old"}
    calls = []
    manager = SimpleNamespace(
        address="https://example.test:8200", verify_tls=False,
        ensure_token_max_ttl=lambda seconds: calls.append(("tune", seconds)),
        create_token=lambda **kwargs: {"client_token": "new", "accessor": "new-accessor", "lease_duration": 3600},
        revoke_accessor=lambda accessor: calls.append(("revoke", accessor)),
    )
    monkeypatch.setattr(service, "get_root_secret_manager", lambda *_: manager)
    with pytest.raises(RuntimeError, match="shorter token TTL"):
        service.create_application_credential("airflow")
    assert calls == [("tune", TEN_YEAR_SECONDS), ("revoke", "new-accessor")]
    assert service.application_credentials["airflow"]["accessor"] == "old"

    manager.create_token = lambda **kwargs: {"client_token": "new", "accessor": "new-accessor", "lease_duration": TEN_YEAR_SECONDS}
    result = service.create_application_credential("airflow")
    assert result["period"] == "87600h"
    assert result["lease_duration"] == TEN_YEAR_SECONDS
    assert calls[-1] == ("revoke", "old")


def test_openbao_tunes_token_max_only_when_needed(monkeypatch):
    from mlox.services.openbao.client import TEN_YEAR_SECONDS

    manager = OpenBaoSecretManager(address="http://example.test", token="root")
    calls = []
    limits = iter([768 * 3600, TEN_YEAR_SECONDS, TEN_YEAR_SECONDS + 1])
    def request(method, path, *, data=None):
        calls.append((method, path, data))
        return {"data": {"max_lease_ttl": next(limits)}} if method == "GET" else {}
    monkeypatch.setattr(manager, "_request", request)
    manager.ensure_token_max_ttl(TEN_YEAR_SECONDS)
    manager.ensure_token_max_ttl(TEN_YEAR_SECONDS)
    assert [call[0] for call in calls] == ["GET", "POST", "GET", "GET"]
    assert calls[1][2] == {"max_lease_ttl": str(TEN_YEAR_SECONDS)}


def test_openbao_scoped_binding_owns_credential_lifecycle(monkeypatch):
    service = OpenBaoDockerService(
        **BASE,
        port="8200",
        mount_path="kv",
        root_token="root",
    )
    captured = {}
    scoped_manager = object()
    shared_manager = object()

    def create_keyfile_manager(infra, *, application_name, period):
        captured["created"] = (infra, application_name, period)
        service.application_credentials[application_name] = {"accessor": "accessor"}
        return scoped_manager

    def revoke(application_name, infra):
        captured["revoked"] = (application_name, infra)
        service.application_credentials.pop(application_name)

    consumer = SimpleNamespace(uuid="consumer-1", name="Airflow Worker")
    lookup = SimpleNamespace(
        get_service_by_uuid=lambda service_uuid: consumer
        if service_uuid == consumer.uuid
        else None
    )
    service.bind_service_lookup(lookup)
    monkeypatch.setattr(service, "get_secret_manager", lambda infra: shared_manager)
    monkeypatch.setattr(service, "create_keyfile_secret_manager", create_keyfile_manager)
    monkeypatch.setattr(
        service,
        "_build_secret_manager_env_binding",
        lambda manager: {"PROVIDER_ENV": "value"},
    )
    monkeypatch.setattr(service, "revoke_application_credential", revoke)

    assert service.get_secret_manager_env_binding() == {"PROVIDER_ENV": "value"}
    assert "created" not in captured
    assert service.get_secret_manager_env_binding("consumer-1") == {
        "PROVIDER_ENV": "value"
    }
    application = "runtime-Airflow-Worker-consumer"
    assert captured["created"] == (lookup, application, "87600h")
    assert service.get_secret_manager_binding_label("consumer-1") == application
    assert service.application_credentials[application]["binding_id"] == "consumer-1"
    assert service.application_credentials[application]["consumer_name"] == (
        "Airflow Worker"
    )

    consumer.name = "Renamed Airflow"
    service.get_secret_manager_env_binding("consumer-1")
    assert captured["created"] == (lookup, application, "87600h")
    assert service.get_secret_manager_binding_label("consumer-1") == application

    service.revoke_secret_manager_env_binding()
    assert application in service.application_credentials
    service.revoke_secret_manager_env_binding("consumer-1")

    assert captured["revoked"] == (application, lookup)
    assert service.application_credentials == {}


def test_openbao_health_wait_requires_real_status(conn, monkeypatch):
    service = _set_exec(
        OpenBaoDockerService(**BASE, port="8200", mount_path="kv"),
        FakeExec(),
    )
    service.setup(conn)
    statuses = iter([{}, {"initialized": False, "sealed": True}])
    monkeypatch.setattr(service, "_bao_json", lambda *args, **kwargs: next(statuses))

    assert service._wait_for_container_health(conn) == {
        "initialized": False,
        "sealed": True,
    }


def test_openbao_bootstrap_uses_unseal_keys_b64(conn, monkeypatch):
    service = _set_exec(
        OpenBaoDockerService(**BASE, port="8200", mount_path="kv"),
        FakeExec(),
    )
    service.setup(conn)
    health = iter(
        [
            {"initialized": False, "sealed": True},
            {"initialized": True, "sealed": True},
        ]
    )
    unseal_calls = []

    monkeypatch.setattr(service, "_wait_for_container_health", lambda *_: next(health))

    def _bao_json(conn, *args, **kwargs):
        if args[:2] == ("operator", "init"):
            return {"root_token": "root", "unseal_keys_b64": ["unseal-key"]}
        if args[:2] == ("operator", "unseal"):
            unseal_calls.append(args[-1])
            return {"sealed": False}
        return {}

    monkeypatch.setattr(service, "_bao_json", _bao_json)
    monkeypatch.setattr(service, "_bao", lambda *args, **kwargs: "")

    service._bootstrap_openbao(conn)

    assert service.root_token == "root"
    assert service.unseal_keys == ["unseal-key"]
    assert unseal_calls == ["unseal-key"]


def test_otel_setup_check_and_read_telemetry(conn):
    service = _set_exec(
        OtelDockerService(
            **BASE,
            relic_endpoint="https://otlp.newrelic.example",
            relic_key="nr-key",
            grafana_cloud_endpoint="https://otlp-gateway-prod-eu-west-2.grafana.net/otlp",
            grafana_cloud_key="Basic abc123",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317",
            port_http="4318",
            port_health="13133",
        ),
        FakeExec(),
    )

    service.setup(conn)
    assert service.service_ports["OTLP gRPC receiver"] == 4317
    secrets = service.get_secrets()
    assert secrets["otel_client_connection"]["collector_url"] == "https://example.test:4317"
    assert secrets["otel_client_connection"]["trusted_certs"] == "CERT"
    assert secrets["otel_client_connection"]["insecure_tls"] is False
    assert secrets["otel_client_connection"]["protocol"] == "otlp_grpc"
    binding = service.get_telemetry_env_binding()
    assert binding["OTEL_EXPORTER_OTLP_ENDPOINT"] == "https://example.test:4317"
    assert binding["OTEL_EXPORTER_OTLP_PROTOCOL"] == "grpc"
    assert binding["MLOX_OTEL_EXPORTER_OTLP_CERTIFICATE_B64"] == "Q0VSVA=="

    replacements = [
        call
        for call in service.exec.calls
        if call[0] == "fs_find_and_replace"
        and call[1][0] == "/tmp/stack/otel-collector-config.yaml"
    ]
    assert len(replacements) == 6
    pipeline_replacements = [
        args
        for _, args, _ in replacements
        if args[1]
        in {
            "__TRACES_EXPORTER_LIST__",
            "__METRICS_EXPORTER_LIST__",
            "__LOGS_EXPORTER_LIST__",
        }
    ]
    assert len(pipeline_replacements) == 3
    for args in pipeline_replacements:
        assert args[2] == "file, otlphttp/new_relic, otlphttp/grafana_cloud"
    block_replacements = {args[1]: args[2] for _, args, _ in replacements}
    assert "otlphttp/new_relic" in block_replacements["__NEW_RELIC_EXPORTER_BLOCK__"]
    assert "api-key" in block_replacements["__NEW_RELIC_EXPORTER_BLOCK__"]
    assert "otlphttp/grafana_cloud" in block_replacements["__GRAFANA_CLOUD_EXPORTER_BLOCK__"]
    assert "Authorization" in block_replacements["__GRAFANA_CLOUD_EXPORTER_BLOCK__"]

    service.exec.service_states["otel-collector"] = "created"
    assert service.check(conn)["status"] == "starting"

    @contextmanager
    def _cm():
        yield conn

    service.exec.files["/tmp/stack/otel-data/telemetry.json"] = "{}"
    bundle = SimpleNamespace(server=SimpleNamespace(get_server_connection=lambda: _cm()))
    assert service.get_telemetry_data(bundle) == "{}"


def test_otel_setup_without_relic_keeps_local_exporters(conn):
    service = _set_exec(
        OtelDockerService(
            **BASE,
            relic_endpoint="",
            relic_key="",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317",
            port_http="4318",
            port_health="13133",
        ),
        FakeExec(),
    )

    service.setup(conn)
    replacements = [
        call
        for call in service.exec.calls
        if call[0] == "fs_find_and_replace"
        and call[1][0] == "/tmp/stack/otel-collector-config.yaml"
    ]
    assert len(replacements) == 6
    pipeline_replacements = [
        args
        for _, args, _ in replacements
        if args[1]
        in {
            "__TRACES_EXPORTER_LIST__",
            "__METRICS_EXPORTER_LIST__",
            "__LOGS_EXPORTER_LIST__",
        }
    ]
    assert len(pipeline_replacements) == 3
    for args in pipeline_replacements:
        assert args[2] == "file"
    block_replacements = {args[1]: args[2] for _, args, _ in replacements}
    assert block_replacements["__NEW_RELIC_EXPORTER_BLOCK__"] == ""
    assert block_replacements["__GRAFANA_CLOUD_EXPORTER_BLOCK__"] == ""


def test_otel_setup_enables_diagnostic_exporter_only_when_requested(conn):
    service = _set_exec(
        OtelDockerService(
            **BASE,
            relic_endpoint="",
            relic_key="",
            diagnostic_exporter="true",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317",
            port_http="4318",
            port_health="13133",
        ),
        FakeExec(),
    )

    service.setup(conn)
    replacements = [
        args
        for name, args, _ in service.exec.calls
        if name == "fs_find_and_replace"
        and args[0] == "/tmp/stack/otel-collector-config.yaml"
        and args[1]
        in {
            "__TRACES_EXPORTER_LIST__",
            "__METRICS_EXPORTER_LIST__",
            "__LOGS_EXPORTER_LIST__",
        }
    ]
    assert len(replacements) == 3
    assert all(args[2] == "debug, file" for args in replacements)


def test_otel_setup_with_grafana_cloud_only(conn):
    service = _set_exec(
        OtelDockerService(
            **BASE,
            relic_endpoint="",
            relic_key="",
            grafana_cloud_endpoint="https://otlp-gateway-prod-eu-west-2.grafana.net/otlp",
            grafana_cloud_key="Basic abc123",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317",
            port_http="4318",
            port_health="13133",
        ),
        FakeExec(),
    )

    service.setup(conn)
    replacements = [
        call
        for call in service.exec.calls
        if call[0] == "fs_find_and_replace"
        and call[1][0] == "/tmp/stack/otel-collector-config.yaml"
    ]
    assert len(replacements) == 6


def test_otel_destination_update_validates_restarts_and_rolls_back(conn):
    service = _set_exec(
        OtelDockerService(
            **BASE,
            relic_endpoint="", relic_key="",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317", port_http="4318", port_health="13133",
        ),
        FakeExec(),
    )
    service.exec.service_states["otel-collector"] = "running"
    result = service.update_destinations(conn, file_destination=False)
    assert result == {
        "updated": False,
        "rolled_back": True,
        "error": "At least one OpenTelemetry destination must be enabled.",
    }
    assert not any(call[0] in {"docker_restart", "tls_setup"} for call in service.exec.calls)
    assert service.file_destination is True


def test_otel_catalog_defaults_handle_omitted_destination_parameters():
    from mlox.config import load_all_service_configs

    config = next(item for item in load_all_service_configs() if item.id == "otel-0.146.1-docker")
    service = config.instantiate_service(params={})
    assert service.file_destination is True
    assert service.influx_service_uuid is None
    assert service.relic_endpoint == "" and service.relic_key == ""
    assert service._pipeline_exporter_list() == "file"


def test_otel_catalog_keeps_explicit_destinations():
    from mlox.config import load_all_service_configs

    config = next(item for item in load_all_service_configs() if item.id == "otel-0.146.1-docker")
    service = config.instantiate_service(params={
        "${MLOX_OTEL_FILE_DESTINATION}": "false",
        "${MLOX_OTEL_INFLUX_SERVICE_UUID}": "influx-id",
    })
    assert service.file_destination is False
    assert service.influx_service_uuid == "influx-id"


def test_otel_destination_update_backs_up_validates_and_restarts(conn):
    service = _set_exec(
        OtelDockerService(
            **BASE, relic_endpoint="", relic_key="",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317", port_http="4318", port_health="13133",
        ),
        FakeExec(),
    )
    service.exec.service_states["otel-collector"] = "running"
    result = service.update_destinations(conn, diagnostic_exporter=True)
    assert result["updated"] is True
    commands = [call[1][0] for call in service.exec.calls if call[0] == "execute"]
    assert any("Back up" in str(call[1][2]) for call in service.exec.calls if call[0] == "execute")
    assert any("validate --config=" in command for command in commands)
    assert any("docker compose --env-file" in command for command in commands)
    assert any("run --rm --no-deps otel-collector" in command for command in commands)
    assert any(call[0] == "docker_restart" for call in service.exec.calls)
    assert not any(call[0] == "tls_setup" for call in service.exec.calls)
    assert all(call[2].get("force_recreate") is True for call in service.exec.calls if call[0] == "docker_restart")


def test_otel_telemetry_missing_before_setup_is_empty(conn, monkeypatch):
    service = _set_exec(
        OtelDockerService(
            **BASE, relic_endpoint="", relic_key="",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317", port_http="4318", port_health="13133",
        ),
        FakeExec(),
    )

    @contextmanager
    def connection():
        yield conn

    bundle = SimpleNamespace(server=SimpleNamespace(get_server_connection=connection))

    def missing(*args, **kwargs):
        raise FileNotFoundError("No telemetry yet")

    monkeypatch.setattr(service.exec, "fs_read_file", missing)
    assert service.get_telemetry_data(bundle) == ""

    def denied(*args, **kwargs):
        raise PermissionError("Unreadable telemetry")

    monkeypatch.setattr(service.exec, "fs_read_file", denied)
    with pytest.raises(PermissionError):
        service.get_telemetry_data(bundle)
    service.file_destination = False
    assert service.get_telemetry_data(bundle) == ""


def test_otel_destination_validation_failure_restores_backup(conn, monkeypatch):
    service = _set_exec(
        OtelDockerService(
            **BASE, relic_endpoint="", relic_key="",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317", port_http="4318", port_health="13133",
        ),
        FakeExec(),
    )
    service.exec.service_states["otel-collector"] = "running"

    def reject_config(connection):
        raise RuntimeError("Collector configuration validation failed.")

    monkeypatch.setattr(service, "_validate_rendered_config", reject_config)
    result = service.update_destinations(conn, diagnostic_exporter=True)

    assert result["updated"] is False
    assert result["rolled_back"] is True
    assert service.diagnostic_exporter is False
    assert any(
        call[0] == "execute" and call[1][2] == "Restore OTel collector config"
        for call in service.exec.calls
    )
    restore_command = next(call[1][0] for call in service.exec.calls if call[0] == "execute" and call[1][2] == "Restore OTel collector config")
    assert "influx-ca.pem.previous" in restore_command
    assert not any(call[0] == "tls_setup" for call in service.exec.calls)


@pytest.mark.parametrize("old_ca_exists", [True, False])
def test_otel_failed_update_restores_previous_influx_ca_and_config(conn, monkeypatch, old_ca_exists):
    import base64
    class StatefulExec(FakeExec):
        def execute(self, connection, command, *, group, description="", **kwargs):
            self._record("execute", command, group, description, kwargs)
            paths = [f"/tmp/stack/{name}" for name in (
                "otel-collector-config.yaml", "service.env", "docker-compose.yaml", "influx-ca.pem",
            )]
            if description == "Back up OTel collector config":
                for path in paths:
                    if path in self.files:
                        self.files[path + ".previous"] = self.files[path]
            elif description == "Restore OTel collector config":
                for path in paths:
                    if path + ".previous" in self.files:
                        self.files[path] = self.files[path + ".previous"]
                    else:
                        self.files.pop(path, None)
            return "ok"

        def fs_copy(self, connection, source, destination):
            super().fs_copy(connection, source, destination)
            self.files[destination] = "new rendered file"

        def fs_create_empty_file(self, connection, path):
            super().fs_create_empty_file(connection, path)
            self.files[path] = ""

    executor = StatefulExec()
    for path, content in {
        "/tmp/stack/otel-collector-config.yaml": "old config",
        "/tmp/stack/service.env": "old environment",
        "/tmp/stack/docker-compose.yaml": "old compose",
        "/tmp/stack/influx-ca.pem": "old CA",
        "/tmp/stack/cert.pem": "old serving certificate",
        "/tmp/stack/key.pem": "old private key",
    }.items():
        executor.files[path] = content
    if not old_ca_exists:
        del executor.files["/tmp/stack/influx-ca.pem"]
    executor.service_states["otel-collector"] = "running"
    service = _set_exec(OtelDockerService(
        **BASE, relic_endpoint="", relic_key="", config="otel/otel-collector-config-0.146.1.yaml",
        port_grpc="4317", port_http="4318", port_health="13133",
    ), executor)
    provider = SimpleNamespace(get_influx_env_binding=lambda: {
        "MLOX_INFLUX_V2_WRITE_ENDPOINT": "https://influx.example/api/v2/write",
        "MLOX_INFLUX_TOKEN": "test-token", "MLOX_INFLUX_ORG": "mlox",
        "MLOX_INFLUX_DATABASE": "telemetry",
        "MLOX_INFLUX_CERTIFICATE_B64": base64.b64encode(b"new CA").decode(),
    })
    monkeypatch.setattr(service, "get_dependent_service", lambda *args, **kwargs: provider)
    monkeypatch.setattr(service, "_validate_rendered_config", lambda conn: (_ for _ in ()).throw(RuntimeError("invalid config")))
    result = service.update_destinations(conn, influx_service_uuid="new-influx")
    assert not result["updated"] and result["rolled_back"]
    if old_ca_exists:
        assert executor.files["/tmp/stack/influx-ca.pem"] == "old CA"
    else:
        assert "/tmp/stack/influx-ca.pem" not in executor.files
    assert executor.files["/tmp/stack/otel-collector-config.yaml"] == "old config"
    assert executor.files["/tmp/stack/service.env"] == "old environment"
    assert executor.files["/tmp/stack/docker-compose.yaml"] == "old compose"
    assert executor.files["/tmp/stack/cert.pem"] == "old serving certificate"
    assert executor.files["/tmp/stack/key.pem"] == "old private key"
    assert service.influx_service_uuid is None


def test_otel_unhealthy_update_rolls_back_and_rechecks_old_configuration(conn, monkeypatch):
    service = _set_exec(OtelDockerService(
        **BASE, relic_endpoint="", relic_key="", config="otel/otel-collector-config-0.146.1.yaml",
        port_grpc="4317", port_http="4318", port_health="13133",
    ), FakeExec())
    calls = []

    def wait(connection):
        calls.append(connection)
        if len(calls) == 1:
            raise RuntimeError("collector did not become ready")

    monkeypatch.setattr(service, "_wait_collector_ready", wait)
    result = service.update_destinations(conn, diagnostic_exporter=True)
    assert not result["updated"] and result["rolled_back"]
    assert not service.diagnostic_exporter
    assert len(calls) == 2
    assert len([call for call in service.exec.calls if call[0] == "docker_restart"]) == 2


def test_otel_influx_destination_uses_contrib_influx_exporter(conn):
    influx = SimpleNamespace(
        capabilities={ServiceCapability.DATABASE},
        get_influx_env_binding=lambda: {
            "MLOX_INFLUX_V2_WRITE_ENDPOINT": "https://influx.example/api/v2/write",
            "MLOX_INFLUX_TOKEN": "secret-token",
            "MLOX_INFLUX_ORG": "mlox",
            "MLOX_INFLUX_DATABASE": "telemetry",
        },
    )
    service = _set_exec(
        OtelDockerService(
            **BASE, relic_endpoint="", relic_key="",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317", port_http="4318", port_health="13133",
            influx_service_uuid="influx-service",
        ),
        FakeExec(),
    )
    service.bind_service_lookup(
        SimpleNamespace(
            get_service_by_uuid=lambda service_uuid: (
                influx if service_uuid == "influx-service" else None
            )
        )
    )
    service.setup(conn)
    assert service._pipeline_exporter_list() == "file, influxdb/influx"
    replacement = next(
        call[1][2] for call in service.exec.calls
        if call[0] == "fs_find_and_replace" and call[1][1] == "__INFLUX_EXPORTER_BLOCK__"
    )
    assert "influxdb/influx" in replacement
    assert "bucket:" in replacement and "token:" in replacement
    pipeline_replacements = [
        args
        for name, args, _ in service.exec.calls
        if name == "fs_find_and_replace"
        if args[1]
        in {
            "__TRACES_EXPORTER_LIST__",
            "__METRICS_EXPORTER_LIST__",
            "__LOGS_EXPORTER_LIST__",
        }
    ]
    assert len(pipeline_replacements) == 3
    for args in pipeline_replacements:
        assert args[2] == "file, influxdb/influx"
    assert not any("secret-token" in str(call) for call in service.get_secrets().values())


def test_otel_compose_passes_all_influx_exporter_environment():
    """The rendered exporter resolves its org and bucket from container env."""

    compose = (
        Path(__file__).parents[2]
        / "mlox/services/otel/docker-compose-otel-0.146.1.yaml"
    ).read_text(encoding="utf-8")

    assert "MY_OTEL_INFLUX_ENDPOINT=${OTEL_INFLUX_ENDPOINT}" in compose
    assert "MY_OTEL_INFLUX_TOKEN=${OTEL_INFLUX_TOKEN}" in compose
    assert "MY_OTEL_INFLUX_ORG=${OTEL_INFLUX_ORG}" in compose
    assert "MY_OTEL_INFLUX_BUCKET=${OTEL_INFLUX_BUCKET}" in compose


def test_otel_check_falls_back_to_underscored_name(conn):
    service = _set_exec(
        OtelDockerService(
            **BASE,
            relic_endpoint="",
            relic_key="",
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317",
            port_http="4318",
            port_health="13133",
        ),
        FakeExec(),
    )

    service.exec.service_states["otel_collector"] = "running"
    assert service.check(conn) == {"status": "running", "docker_state": "running"}


def test_otel_setup_normalizes_encoded_grafana_auth_header(conn):
    service = _set_exec(
        OtelDockerService(
            **BASE,
            relic_endpoint="",
            relic_key="",
            grafana_cloud_endpoint="https://otlp-gateway-prod-eu-west-2.grafana.net/otlp",
            grafana_cloud_key='"Basic%20abc123=="',
            config="otel/otel-collector-config-0.146.1.yaml",
            port_grpc="4317",
            port_http="4318",
            port_health="13133",
        ),
        FakeExec(),
    )

    service.setup(conn)
    env_lines = service.exec.appended.get("/tmp/stack/service.env", [])
    assert "OTEL_GRAFANA_CLOUD_KEY=Basic abc123==" in env_lines


def test_mlflow_setup_check_and_list_models(conn, monkeypatch):
    service = _set_exec(
        MLFlowDockerService(**BASE, ui_user="ml", ui_pw="pw", port="5000"),
        FakeExec(),
    )
    service.setup(conn)

    class _Model:
        def __init__(self, name, version):
            self.name = name
            self.description = ""
            self.version = version
            self.current_stage = "None"
            self.aliases = []
            self.status = "READY"
            self.tags = {}
            self.last_updated_timestamp = 1730000000000
            self.run_id = "run-1"

    class _Client:
        def search_registered_models(self, filter_string="", max_results=10):
            return [1, 2]

        def search_model_versions(self, filter_string="", max_results=250):
            return [_Model("demo", "1")]

    monkeypatch.setattr(
        "mlox.services.mlflow.docker.create_mlflow_client", lambda *_: _Client()
    )

    out = service.check(conn)
    assert out["status"] == "running"
    models = service.list_models()
    assert models[0]["Model"] == "demo"


def test_mlflow_load_artifact_downloads_registered_model_root_json(
    monkeypatch,
):
    calls = []

    class _Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"columns": ["x"], "data": [[1]]}

    class _Client:
        def get_model_version_download_uri(self, name, version):
            calls.append(("download-uri", name, version))
            return "https://mlflow.example/api/2.0/mlflow-artifacts/artifacts/model"

    monkeypatch.setattr(
        mlflow_artifacts.mlflow,
        "set_tracking_uri",
        lambda uri: calls.append(("tracking", uri)),
    )
    monkeypatch.setattr(
        mlflow_artifacts.mlflow,
        "set_registry_uri",
        lambda uri: calls.append(("registry", uri)),
    )
    monkeypatch.setattr(
        mlflow_artifacts.mlflow.tracking,
        "MlflowClient",
        _Client,
    )
    monkeypatch.setattr(
        mlflow_artifacts,
        "get_default_host_creds",
        lambda root_uri: calls.append(("host-creds", root_uri)) or root_uri,
    )
    monkeypatch.setattr(
        mlflow_artifacts,
        "http_request",
        lambda host_creds, endpoint, method, **kwargs: calls.append(
            ("request", host_creds, endpoint, method, kwargs)
        )
        or _Response(),
    )

    service = MLFlowDockerService(
        **BASE,
        ui_user="user",
        ui_pw="pw",
        port=5000,
    )
    service.service_url = "https://mlflow.example"

    result = service.load_artifact("Demo", "1", "input_example.json")

    assert result == {"columns": ["x"], "data": [[1]]}
    assert ("download-uri", "Demo", "1") in calls
    request_calls = [call for call in calls if call[0] == "request"]
    assert request_calls[0][1] == (
        "https://mlflow.example/api/2.0/mlflow-artifacts/artifacts/model"
    )
    assert request_calls[0][2] == "/input_example.json"
    assert request_calls[0][3] == "GET"
    assert request_calls[0][4]["timeout"] == mlflow_artifacts.DEFAULT_TIMEOUT
    assert request_calls[0][4]["max_retries"] == 0


def test_mlflow_artifact_helper_resolves_mlflow_artifacts_uri():
    resolved = mlflow_artifacts._join_artifact_uri(
        "mlflow-artifacts:/1/run-1/artifacts/model",
        "input_example.json",
        "https://mlflow.example/mlflow",
    )

    assert resolved == (
        "https://mlflow.example/mlflow/api/2.0/mlflow-artifacts/artifacts/"
        "1/run-1/artifacts/model/input_example.json"
    )


def test_mlflow_mlserver_setup_check_and_is_model(conn):
    service = _set_exec(
        MLFlowMLServerDockerService(
            **BASE,
            dockerfile="mlflow_mlserver/dockerfile-mlflow-mlserver-3.8.1",
            port="8080",
            model="my-model/1",
            tracking_uri="https://tracking.example",
            tracking_user="u",
            tracking_pw="p",
            user="api",
            pw="pw",
        ),
        FakeExec(),
    )

    assert service.name.startswith("my-model/1@")
    assert service.target_path.endswith("-8080")

    service.setup(conn)
    service.exec.service_states[service.compose_service_names["MLServer"]] = "running"
    service.exec.execute_result = "200"
    assert service.check(conn) == {"status": "running"}

    service.exec.execute_result = "503"
    assert service.check(conn)["status"] == "unknown"

    service.exec.service_states[service.compose_service_names["MLServer"]] = "exited"
    assert service.check(conn) == {"status": "stopped"}

    assert service.is_model("my-model/1") is True
    service.get_dependent_service_by_name = lambda name: object()
    assert service.is_model("registry:my-model:1") is True
    assert service.is_model("registry:my-model") is False


def test_mlflow_mlserver_example_uses_dataframe_split_for_dataframe_artifacts():
    service = MLFlowMLServerDockerService(
        **BASE,
        dockerfile="mlflow_mlserver/dockerfile-mlflow-mlserver-3.8.1",
        port="6433",
        model="Demo/13",
        tracking_uri="https://tracking.example",
        tracking_user="u",
        tracking_pw="p",
        user="api",
        pw="pw",
    )
    service.service_url = "https://mlserver.example"

    example = service.get_example(
        {"name": "Demo", "version": "13"},
        {
            "columns": ["interested_party_id", "event_id"],
            "data": [["party-1", "event-1"]],
        },
    )
    payload = json.loads(example.split("  -d '", 1)[1].rstrip("'"))

    assert payload == {
        "dataframe_split": {
            "columns": ["interested_party_id", "event_id"],
            "data": [["party-1", "event-1"]],
        }
    }


def test_mlflow_gateway_example_uses_dataframe_split_for_dataframe_artifacts():
    service = MLFlowGatewayDockerService(
        **BASE,
        dockerfile="mlflow_gateway/dockerfile-mlflow-gateway-3.8.1",
        serve_script="mlflow_gateway/serve.py",
        start_script="mlflow_gateway/start_gateway.sh",
        port="6436",
        tracking_uri="https://tracking.example",
        tracking_user="u",
        tracking_pw="p",
        requirements_txt="",
        user="api",
        pw="pw",
        registry_uuid="registry-1",
    )
    service.service_url = "https://gateway.example"

    example = service.get_example(
        {"name": "Demo", "version": "13"},
        {
            "columns": ["interested_party_id", "event_id"],
            "data": [["party-1", "event-1"]],
        },
    )
    payload = json.loads(example.split("  -d '", 1)[1].rstrip("'"))

    assert "input_data" not in payload
    assert payload["dataframe_split"] == {
        "columns": ["interested_party_id", "event_id"],
        "data": [["party-1", "event-1"]],
    }
    assert payload["registry_model_name"] == "Demo"
    assert payload["registry_model_version"] == "13"


def test_mlflow_gateway_example_unwraps_data_only_artifacts_for_input_data():
    service = MLFlowGatewayDockerService(
        **BASE,
        dockerfile="mlflow_gateway/dockerfile-mlflow-gateway-3.8.1",
        serve_script="mlflow_gateway/serve.py",
        start_script="mlflow_gateway/start_gateway.sh",
        port="6436",
        tracking_uri="https://tracking.example",
        tracking_user="u",
        tracking_pw="p",
        requirements_txt="",
        user="api",
        pw="pw",
        registry_uuid="registry-1",
    )
    service.service_url = "https://gateway.example"

    example = service.get_example(
        {"name": "Demo", "version": "13"},
        {"data": [["company-1"]]},
    )
    payload = json.loads(example.split("  -d '", 1)[1].rstrip("'"))

    assert payload["input_data"] == [["company-1"]]
    assert "dataframe_split" not in payload
    assert payload["registry_model_name"] == "Demo"
    assert payload["registry_model_version"] == "13"


def test_mlflow_gateway_setup_check_and_is_model(conn):
    service = _set_exec(
        MLFlowGatewayDockerService(
            **BASE,
            dockerfile="mlflow_gateway/dockerfile-mlflow-gateway-3.8.1",
            serve_script="mlflow_gateway/serve.py",
            start_script="mlflow_gateway/start_gateway.sh",
            port="8081",
            tracking_uri="https://tracking.example",
            tracking_user="u",
            tracking_pw="p",
            requirements_txt="scikit-learn==1.7.2\n",
            cache_max_models="3",
            cache_ttl_days="10",
            user="api",
            pw="pw",
        ),
        FakeExec(),
    )

    assert service.target_path.endswith("-8081")

    service.setup(conn)
    assert (
        service.exec.files["/tmp/stack-8081/gateway-requirements.txt"]
        == "scikit-learn==1.7.2\n"
    )
    assert service.service_url == "https://example.test:8081"
    env_lines = service.exec.appended["/tmp/stack-8081/service.env"]
    assert "MLOX_GATEWAY_CACHE_MAX_MODELS=3" in env_lines
    assert "MLOX_GATEWAY_CACHE_TTL_DAYS=10" in env_lines
    assert service.secret_manager_uuid is None
    assert service.telemetry_uuid is None
    assert not any("OTEL_EXPORTER_" in line for line in env_lines)
    assert not any("MLOX_SECRET_MANAGER_" in line for line in env_lines)

    service.exec.service_states[service.compose_service_names["MLflow Gateway"]] = "running"
    service.exec.execute_result = "200"
    assert service.check(conn) == {"status": "running"}

    service.exec.execute_result = "503"
    assert service.check(conn)["status"] == "unknown"

    service.exec.service_states[service.compose_service_names["MLflow Gateway"]] = "exited"
    assert service.check(conn) == {"status": "stopped"}

    service.get_dependent_service_by_name = lambda name: object()
    assert service.is_model("registry:my-model:1") is True
    assert service.is_model("registry:my-model") is False
    assert service.is_model("my-model/1") is False
    assert not any(
        call[0] == "fs_copy" and call[1][1].endswith("/otel_client.py")
        for call in service.exec.calls
    )


def test_mlflow_gateway_can_bind_and_unbind_telemetry(conn):
    service = _set_exec(
        MLFlowGatewayDockerService(
            **BASE,
            dockerfile="mlflow_gateway/dockerfile-mlflow-gateway-3.8.1",
            serve_script="mlflow_gateway/serve.py",
            start_script="mlflow_gateway/start_gateway.sh",
            port="8083",
            tracking_uri="https://tracking.example",
            tracking_user="u",
            tracking_pw="p",
        ),
        FakeExec(),
    )
    from mlox.service import AbstractObservabilityService

    class TelemetryProvider(AbstractObservabilityService):
        uuid = "otel-1"
        capabilities = {ServiceCapability.OBSERVABILITY}

        def get_telemetry_env_binding(self):
            return {
                "OTEL_EXPORTER_OTLP_ENDPOINT": "https://otel.example:4317",
                "OTEL_EXPORTER_OTLP_PROTOCOL": "grpc",
                "MLOX_OTEL_EXPORTER_OTLP_CERTIFICATE_B64": "Q0VSVElGSUNBVEU=",
            }

    telemetry = TelemetryProvider()
    assert ServiceCapability.SECRET_MANAGER_BINDING in service.capabilities
    assert ServiceCapability.TELEMETRY_BINDING in service.capabilities
    lookup = SimpleNamespace(
        get_service_by_uuid=lambda uuid: telemetry if uuid == telemetry.uuid else None,
        get_service_by_name=lambda name: None,
    )
    service.bind_service_lookup(lookup)
    service.state = "running"
    env_path = "/tmp/stack-8083/service.env"
    service.exec.files[env_path] = "MLFLOW_GATEWAY_PORT=8083\n"

    service.bind_telemetry(telemetry.uuid, conn)

    env = service.exec.files[env_path]
    assert service.telemetry_uuid == telemetry.uuid
    assert "MLFLOW_GATEWAY_PORT=8083" in env
    assert "OTEL_EXPORTER_OTLP_ENDPOINT=https://otel.example:4317" in env
    assert "OTEL_EXPORTER_OTLP_PROTOCOL=grpc" in env
    assert "MLOX_OTEL_EXPORTER_OTLP_CERTIFICATE_B64=Q0VSVElGSUNBVEU=" in env
    assert "/tmp/stack-8083/otel-ca.pem" not in service.exec.files
    assert any(call[0] == "docker_restart" for call in service.exec.calls)

    service.unbind_telemetry(conn)

    assert service.telemetry_uuid is None
    assert "OTEL_EXPORTER_" not in service.exec.files[env_path]
    assert "OTEL_RESOURCE_ATTRIBUTES" not in service.exec.files[env_path]


def test_mlflow_gateway_setup_ignores_unresolved_requirements_placeholder(conn):
    service = _set_exec(
        MLFlowGatewayDockerService(
            **BASE,
            dockerfile="mlflow_gateway/dockerfile-mlflow-gateway-3.8.1",
            serve_script="mlflow_gateway/serve.py",
            start_script="mlflow_gateway/start_gateway.sh",
            port="8082",
            tracking_uri="https://tracking.example",
            tracking_user="u",
            tracking_pw="p",
            requirements_txt="${GATEWAY_REQUIREMENTS_TXT}",
            cache_max_models="${GATEWAY_CACHE_MAX_MODELS}",
            cache_ttl_days="${GATEWAY_CACHE_TTL_DAYS}",
        ),
        FakeExec(),
    )

    service.setup(conn)
    assert service.exec.files["/tmp/stack-8082/gateway-requirements.txt"] == ""
    env_lines = service.exec.appended["/tmp/stack-8082/service.env"]
    assert "MLOX_GATEWAY_CACHE_MAX_MODELS=10" in env_lines
    assert "MLOX_GATEWAY_CACHE_TTL_DAYS=10" in env_lines


def test_ollama_setup_check_and_secrets(conn):
    service = _set_exec(
        OllamaDockerService(
            **BASE,
            port="11434",
            user="api",
            pw="pw",
            ollama_script="ollama/entrypoint.sh",
            ollama_models=["llama3", "llama3", "qwen2.5:0.5b"],
            keep_alive="12h",
        ),
        FakeExec(),
    )

    assert service.target_path.endswith("-11434")

    service.setup(conn)
    assert service.service_url == "https://example.test:11434"
    env_lines = service.exec.appended["/tmp/stack-11434/service.env"]
    assert "OLLAMA_ENDPOINT_URL=example.test" in env_lines
    assert "OLLAMA_ENDPOINT_PORT=11434" in env_lines
    assert "OLLAMA_KEEP_ALIVE=12h" in env_lines
    assert "MY_OLLAMA_MODELS=llama3,qwen2.5:0.5b" in env_lines

    service.exec.service_states[service.compose_service_names["Ollama"]] = "running"
    service.exec.execute_result = "200"
    assert service.check(conn) == {"status": "running"}

    service.exec.execute_result = "401"
    assert service.check(conn) == {"status": "unknown", "http_code": "401"}

    service.exec.service_states[service.compose_service_names["Ollama"]] = "exited"
    assert service.check(conn) == {"status": "stopped"}

    assert service.get_secrets()["ollama_basic_auth"] == {
        "username": "api",
        "password": "pw",
        "service_url": "https://example.test:11434",
    }


def test_ollama_models_survive_a_save_and_reload_round_trip():
    """Regression test: a TUI materialize step that joined ollama_models into
    a CSV string (instead of keeping it a list) would construct fine here
    (Python doesn't enforce dataclass field types) but fail on project
    reload with dacite.exceptions.WrongTypeError - see
    tests/unit/tui/test_service_setup_forms.py::test_ollama_setup_spec_materializes_models_as_a_list.
    """
    from mlox import utils

    service = OllamaDockerService(
        **BASE,
        port="11434",
        ollama_models=["llama3", "mistral"],
    )

    as_dict = utils.dataclass_to_dict(service)
    restored = utils.dict_to_dataclass(as_dict)

    assert restored.ollama_models == ["llama3", "mistral"]


def test_airflow_setup_and_check(conn, monkeypatch):
    service = _set_exec(
        AirflowDockerService(
            **BASE,
            path_dags="/data/dags",
            path_output="/data/output",
            ui_user="airflow",
            ui_pw="airflowpw",
            port="8080",
            secret_path="team-a",
        ),
        FakeExec(),
    )
    service.setup(conn)
    assert service.service_urls["Airflow UI"] == "https://example.test:8080/team-a"

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return b'{\"version\":\"3.0\"}'

    monkeypatch.setattr("mlox.services.airflow.docker.urllib.request.urlopen", lambda *args, **kwargs: _Resp())
    out = service.check(conn)
    assert out["status"] == "running"
    assert out["version"] == "3.0"


def test_airflow_list_workflows_loads_dags_and_latest_runs(conn, monkeypatch):
    service = _set_exec(
        AirflowDockerService(
            **BASE,
            path_dags="/data/dags",
            path_output="/data/output",
            ui_user="airflow",
            ui_pw="airflowpw",
            port="8080",
        ),
        FakeExec(),
    )
    service.setup(conn)
    seen_urls = []

    class _Resp:
        def __init__(self, payload: dict):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

    def fake_urlopen(request, *args, **kwargs):
        seen_urls.append(request.full_url)
        if request.full_url.endswith("/auth/token"):
            assert request.get_method() == "POST"
            assert json.loads(request.data.decode("utf-8")) == {
                "username": "airflow",
                "password": "airflowpw",
            }
            return _Resp({"access_token": "jwt-token"})
        assert request.headers["Authorization"] == "Bearer jwt-token"
        if request.full_url.endswith("/api/v2/dags?limit=100"):
            return _Resp(
                {
                    "dags": [
                        {
                            "dag_id": "daily_train",
                            "timetable_summary": "@daily",
                            "is_paused": False,
                            "is_active": True,
                            "owners": ["ml"],
                            "tags": [{"name": "training"}],
                            "fileloc": "/opt/airflow/dags/train.py",
                        }
                    ]
                }
            )
        assert "/api/v2/dags/daily_train/dagRuns?" in request.full_url
        return _Resp(
            {
                "dag_runs": [
                    {
                        "dag_run_id": "scheduled__2026-07-10",
                        "state": "success",
                        "logical_date": "2026-07-10T00:00:00+00:00",
                        "end_date": "2026-07-10T00:05:00+00:00",
                    }
                ]
            }
        )

    monkeypatch.setattr(
        "mlox.services.airflow.docker.urllib.request.urlopen",
        fake_urlopen,
    )

    workflows = service.list_workflows()

    assert workflows == [
        {
            "id": "daily_train",
            "name": "daily_train",
            "schedule": "@daily",
            "is_paused": False,
            "is_active": True,
            "owners": "ml",
            "tags": "training",
            "fileloc": "/opt/airflow/dags/train.py",
            "last_run_id": "scheduled__2026-07-10",
            "last_run_state": "success",
            "last_run_start": "2026-07-10T00:00:00+00:00",
            "last_run_end": "2026-07-10T00:05:00+00:00",
        }
    ]
    assert seen_urls[0] == "https://example.test:8080/auth/token"
    assert seen_urls[1] == (
        "https://example.test:8080/api/v2/dags?limit=100"
    )


def test_airflow_list_workflows_falls_back_to_v1_basic_auth(conn, monkeypatch):
    service = _set_exec(
        AirflowDockerService(
            **BASE,
            path_dags="/data/dags",
            path_output="/data/output",
            ui_user="airflow",
            ui_pw="airflowpw",
            port="8080",
        ),
        FakeExec(),
    )
    service.setup(conn)
    seen_urls = []

    class _Resp:
        def __init__(self, payload: dict):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

    def fake_urlopen(request, *args, **kwargs):
        seen_urls.append(request.full_url)
        if request.full_url.endswith("/auth/token"):
            raise HTTPError(
                request.full_url,
                404,
                "Not Found",
                hdrs=None,
                fp=BytesIO(),
            )
        if "/api/v2/" in request.full_url:
            raise HTTPError(
                request.full_url,
                404,
                "Not Found",
                hdrs=None,
                fp=BytesIO(),
            )
        assert request.headers["Authorization"].startswith("Basic ")
        if request.full_url.endswith("/api/v1/dags?limit=100"):
            return _Resp(
                {
                    "dags": [
                        {
                            "dag_id": "legacy_dag",
                            "schedule_interval": "@hourly",
                            "is_paused": False,
                            "is_active": True,
                        }
                    ]
                }
            )
        assert "/api/v1/dags/legacy_dag/dagRuns?" in request.full_url
        return _Resp({"dag_runs": []})

    monkeypatch.setattr(
        "mlox.services.airflow.docker.urllib.request.urlopen",
        fake_urlopen,
    )

    workflows = service.list_workflows()

    assert workflows[0]["name"] == "legacy_dag"
    assert workflows[0]["schedule"] == "@hourly"
    assert seen_urls[:3] == [
        "https://example.test:8080/auth/token",
        "https://example.test:8080/api/v1/dags?limit=100",
        "https://example.test:8080/auth/token",
    ]


def test_airflow_secret_manager_binding_updates_env_restarts_and_revokes(conn):
    class SecretManagerProvider(AbstractSecretManagerService):
        uuid = "manager-1"
        capabilities = {ServiceCapability.SECRET_MANAGER}

        def __init__(self):
            self.revoked = []

        def get_secret_manager(self, infra):
            raise AssertionError("The provider-specific environment should be used.")

        def get_secret_manager_env_binding(self, binding_id=None):
            return {
                "CUSTOM_SECRET_ENDPOINT": "https://secrets.test",
                "CUSTOM_SECRET_TOKEN": f"token-for-{binding_id}",
            }

        def revoke_secret_manager_env_binding(self, binding_id=None):
            self.revoked.append(binding_id)

    provider = SecretManagerProvider()
    service = _set_exec(
        AirflowDockerService(
            **BASE,
            path_dags="/data/dags",
            path_output="/data/output",
            ui_user="airflow",
            ui_pw="airflowpw",
            port="8080",
        ),
        FakeExec(),
    )
    lookup = SimpleNamespace(
        get_service_by_uuid=lambda service_uuid: provider
        if service_uuid == provider.uuid
        else None,
        get_service_by_name=lambda service_name: None,
    )
    service.bind_service_lookup(lookup)
    service.setup(conn)
    service.state = "running"
    env_path = "/tmp/stack/service.env"
    service.exec.files[env_path] = (
        "_AIRFLOW_OUT_PORT=8080\n"
        "UNRELATED=value\n"
    )
    expose_call_start = len(service.exec.calls)

    service.bind_secret_manager("manager-1", conn)

    assert service.secret_manager_uuid == "manager-1"
    assert service.exec.files[env_path] == (
        "_AIRFLOW_OUT_PORT=8080\n"
        "UNRELATED=value\n"
        "# mlox:secret-manager:begin\n"
        "CUSTOM_SECRET_ENDPOINT=https://secrets.test\n"
        f"CUSTOM_SECRET_TOKEN=token-for-{service.uuid}\n"
        "# mlox:secret-manager:end\n"
    )
    expose_calls = service.exec.calls[expose_call_start:]
    assert (
        "docker_up",
        ("/tmp/stack/docker-compose.yaml", "/tmp/stack/service.env"),
        {},
    ) in expose_calls

    service.unbind_secret_manager(conn)

    assert service.secret_manager_uuid is None
    assert service.exec.files[env_path] == "_AIRFLOW_OUT_PORT=8080\nUNRELATED=value\n"
    assert provider.revoked == [service.uuid]


def test_airflow_compose_templates_pass_secret_manager_env():
    for filename in (
        "docker-compose-airflow-2.9.2.yaml",
        "docker-compose-airflow-3.1.3.yaml",
    ):
        content = Path("mlox/services/airflow", filename).read_text()
        assert "env_file:" in content
        assert "- ./service.env" in content
        assert "MLOX_SECRET_MANAGER_KEYFILE:" not in content


def _make_litellm_service(**overrides):
    kwargs = dict(
        litellm_config="litellm/litellm-config.yaml",
        ui_user="litellm",
        ui_pw="pw",
        ui_port="8000",
        service_port="4000",
        slack_webhook="https://hooks.slack.test",
        api_key="k",
    )
    kwargs.update(overrides)
    return _set_exec(LiteLLMDockerService(**BASE, **kwargs), FakeExec())


def test_litellm_setup_writes_empty_model_list_and_check_states(conn):
    service = _make_litellm_service()

    service.setup(conn)
    assert "Ollama" not in service.compose_service_names
    rendered = service.exec.files["/tmp/stack/litellm-config.yaml"]
    assert "model_list: []" in rendered

    # The compose file maps only ui_port to the container's internal 4000;
    # "Service" must resolve to the host-reachable ui_port, not that
    # internal container port, or every real client (chat completions,
    # the TUI's model-management client) gets connection refused.
    assert service.service_urls["Service"] == "https://example.test:8000"
    assert service.service_ports["Service"] == 8000

    for compose_name in service.compose_service_names.values():
        service.exec.service_states[compose_name] = "running"
    assert service.check(conn)["status"] == "running"

    # created/restarting yields "starting"
    states = list(service.compose_service_names.values())
    service.exec.service_states[states[0]] = "created"
    assert service.check(conn)["status"] == "starting"


def test_litellm_list_supported_models_queries_the_running_gateway(conn, monkeypatch):
    service = _make_litellm_service(slack_webhook="")
    service.setup(conn)

    class FakeClient:
        def __init__(self, address, api_key):
            self.address = address
            self.api_key = api_key

        def list_models(self):
            return [
                {
                    "model_name": "tinyllama",
                    "litellm_params": {"model": "ollama/tinyllama"},
                }
            ]

    monkeypatch.setattr("mlox.services.litellm.docker.LiteLLMClient", FakeClient)

    models = service.list_supported_models()
    assert models == [
        {
            "name": "tinyllama",
            "version": "-",
            "type": "LiteLLM",
            "status": service.state,
            "model_uri": "ollama/tinyllama",
        }
    ]
    assert service.is_model("tinyllama")
    assert not service.is_model("missing")


def test_litellm_list_supported_models_returns_empty_on_client_error(conn, monkeypatch):
    service = _make_litellm_service(slack_webhook="")
    service.setup(conn)

    class BrokenClient:
        def __init__(self, address, api_key):
            pass

        def list_models(self):
            raise RuntimeError("unreachable")

    monkeypatch.setattr("mlox.services.litellm.docker.LiteLLMClient", BrokenClient)
    assert service.list_supported_models() == []


def test_tsm_service_get_secret_manager_paths(monkeypatch):
    class _Tiny:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    monkeypatch.setattr("mlox.services.tsm.service.TinySecretManager", _Tiny)
    monkeypatch.setattr("mlox.services.tsm.service.dataclass_to_dict", lambda _s: {"ok": 1})

    server = SimpleNamespace(
        uuid="srv-1",
        mlox_user=SimpleNamespace(home="/home/mlox"),
    )
    infra = SimpleNamespace(
        bundles=[SimpleNamespace(server=server)],
        get_server_by_uuid=lambda _uuid: server,
    )

    svc = TSMService(**BASE, pw="vaultpw", server_uuid=None)
    svc.secrets_abs_path = "/secure/secrets"
    sm_abs = svc.get_secret_manager(infra)
    assert sm_abs.kwargs["secrets_abs_path"] == "/secure/secrets"

    svc2 = TSMService(**BASE, pw="vaultpw", server_uuid="srv-1")
    svc2.target_path = "/home/mlox/stacks/demo"
    sm_rel = svc2.get_secret_manager(infra)
    assert sm_rel.args[1] == "/stacks/demo"


def test_tsm_service_lifecycle(conn):
    service = _set_exec(
        TSMService(**BASE, pw="vaultpw", server_uuid="srv-1"),
        FakeExec(),
    )

    service.setup(conn)
    assert service.state == "running"

    assert service.spin_up(conn) is True
    assert service.state == "running"

    assert service.spin_down(conn) is True
    assert service.state == "stopped"

    service.teardown(conn)
    assert service.state == "un-initialized"
    assert ("fs_delete_dir", ("/tmp/stack",), {}) in service.exec.calls


def test_openbao_secret_manager_core_paths(monkeypatch):
    manager = OpenBaoSecretManager(address="bao.local/", token="tok", mount_path="/kv/")
    assert manager.address == "http://bao.local"
    assert manager.mount_path == "kv"
    calls = []

    def _request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if method == "GET" and path == "/v1/sys/health":
            return {"initialized": True, "sealed": False}
        if method == "GET" and path == "/v1/sys/init":
            return {"initialized": True}
        if method == "POST" and path == "/v1/sys/init":
            return {"root_token": "root", "keys_base64": ["key"]}
        if method == "POST" and path == "/v1/sys/unseal":
            return {"sealed": False}
        if method == "GET" and path == "/v1/sys/mounts":
            return {"data": {}}
        if method == "POST" and path == "/v1/sys/mounts/kv":
            return {}
        if method == "POST" and path == "/v1/sys/policy/mlox":
            return {}
        if method == "GET" and path == "/v1/sys/auth":
            return {"data": {}}
        if method == "POST" and path == "/v1/sys/auth/userpass":
            return {}
        if method == "POST" and path == "/v1/auth/userpass/users/alice":
            return {}
        if method == "POST" and path == "/v1/auth/userpass/login/alice":
            assert kwargs.get("include_token") is False
            return {"auth": {"client_token": "user-token"}}
        if method == "PUT" and path == "/v1/sys/audit/file":
            return {}
        if method == "GET" and path == "/v1/kv/metadata":
            return {"data": {"keys": ["a/"]}}
        if method == "GET" and path == "/v1/kv/data/a":
            return {"data": {"data": {"x": 1}}}
        if method == "POST" and path.startswith("/v1/auth/token/create"):
            return {"auth": {"client_token": "child-token"}}
        if method == "GET" and path == "/v1/auth/token/lookup-self":
            return {"data": {"ttl": 300}}
        if method == "POST" and path == "/v1/auth/token/lookup":
            return {"data": {"ttl": 300}}
        if method == "POST" and path == "/v1/auth/token/lookup-accessor":
            return {"data": {"ttl": 300, "renewable": True}}
        if method == "POST" and path == "/v1/auth/token/renew-self":
            return {"auth": {"client_token": "tok", "lease_duration": 300}}
        if method == "POST" and path == "/v1/auth/token/renew-accessor":
            return {"auth": {"lease_duration": 300, "renewable": True}}
        if method == "POST" and path == "/v1/auth/token/revoke-accessor":
            return {}
        return {}

    monkeypatch.setattr(manager, "_request", _request)
    assert manager.is_working() is True
    assert manager.init_status() is True
    assert manager.initialize(1, 1)["root_token"] == "root"
    assert manager.unseal("key")["sealed"] is False
    manager.enable_kv_v2("kv")
    manager.ensure_kv_v2("kv")
    manager.write_policy("mlox", "path \"kv/*\" {}")
    manager.ensure_userpass_auth()
    manager.create_or_update_userpass_user("alice", "pw", policies=["mlox"])
    assert manager.login_userpass("alice", "pw")["client_token"] == "user-token"
    manager.enable_file_audit()
    assert manager.list_secrets(keys_only=False) == {"a": {"x": 1}}
    manager.save_secret("x", "{\"y\":1}")
    assert manager.create_token(300)["client_token"] == "child-token"
    assert manager.lookup_self()["ttl"] == 300
    assert manager.lookup_token("tok")["ttl"] == 300
    assert manager.lookup_accessor("acc")["ttl"] == 300
    assert manager.renew_self(300)["lease_duration"] == 300
    assert manager.renew_accessor("acc", 300)["lease_duration"] == 300
    manager.revoke_accessor("acc")
    assert manager.get_access_secrets()["mount_path"] == "kv"
    assert ("POST", "/v1/sys/init") in [(method, path) for method, path, _ in calls]
    assert ("POST", "/v1/sys/unseal") in [(method, path) for method, path, _ in calls]
    assert ("POST", "/v1/sys/mounts/kv") in [
        (method, path) for method, path, _ in calls
    ]
    assert ("POST", "/v1/sys/policy/mlox") in [
        (method, path) for method, path, _ in calls
    ]
    assert ("POST", "/v1/sys/auth/userpass") in [
        (method, path) for method, path, _ in calls
    ]
    assert ("POST", "/v1/auth/userpass/users/alice") in [
        (method, path) for method, path, _ in calls
    ]
    assert ("POST", "/v1/auth/userpass/login/alice") in [
        (method, path) for method, path, _ in calls
    ]
    assert ("POST", "/v1/auth/token/renew-self") in [
        (method, path) for method, path, _ in calls
    ]
    assert ("POST", "/v1/auth/token/renew-accessor") in [
        (method, path) for method, path, _ in calls
    ]
    assert ("POST", "/v1/auth/token/revoke-accessor") in [
        (method, path) for method, path, _ in calls
    ]
    assert ("PUT", "/v1/sys/audit/file") in [
        (method, path) for method, path, _ in calls
    ]

    def _api_audit_blocked(method, path, **kwargs):
        assert method == "PUT"
        assert path == "/v1/sys/audit/file"
        return {
            "errors": [
                "cannot enable audit device via API; use declarative, "
                "config-based audit device management instead"
            ]
        }

    monkeypatch.setattr(manager, "_request", _api_audit_blocked)
    manager.enable_file_audit()

    def _raise_404(method, path, **kwargs):
        raise HTTPError(url="http://bao", code=404, msg="not found", hdrs=None, fp=None)

    monkeypatch.setattr(manager, "_request", _raise_404)
    assert manager.load_secret("missing") is None


def test_openbao_secret_manager_retries_403_after_token_renewal(monkeypatch):
    manager = OpenBaoSecretManager(
        address="https://bao.local",
        token="expired-token",
        mount_path="kv",
        token_renewal_callback=lambda: "renewed-token",
    )
    calls = []

    class _Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"data":{"data":{"ok":true}}}'

    def fake_urlopen(request, **kwargs):
        token = dict(request.header_items()).get("X-vault-token")
        calls.append((request.full_url, token))
        if len(calls) == 1:
            raise HTTPError(
                request.full_url,
                403,
                "Forbidden",
                {},
                BytesIO(b'{"errors":["permission denied"]}'),
            )
        return _Response()

    monkeypatch.setattr("mlox.services.openbao.client.urlopen", fake_urlopen)

    assert manager.load_secret("demo") == {"ok": True}
    assert manager.token == "renewed-token"
    assert [token for _, token in calls] == ["expired-token", "renewed-token"]


def test_openbao_service_rotates_client_token_when_renewal_fails(monkeypatch):
    service = OpenBaoDockerService(
        **BASE,
        port="8200",
        mount_path="kv",
        root_token="root",
        client_token="expired-token",
        kv_policy_name="mlox-kv",
    )

    def fail_renew(self, increment=None):
        raise HTTPError(
            self.address,
            403,
            "Forbidden",
            {},
            BytesIO(b'{"errors":["expired token"]}'),
        )

    def create_token(self, *args, **kwargs):
        return {
            "client_token": "rotated-token",
            "accessor": "rotated-accessor",
            "lease_duration": 86400,
            "renewable": True,
        }

    monkeypatch.setattr(OpenBaoSecretManager, "renew_self", fail_renew)
    monkeypatch.setattr(OpenBaoSecretManager, "create_token", create_token)

    auth = service._renew_or_rotate_client_token("https://bao.local:8200")

    assert auth is not None
    assert auth["client_token"] == "rotated-token"
    assert service.client_token == "rotated-token"
    assert service.client_token_accessor == "rotated-accessor"
