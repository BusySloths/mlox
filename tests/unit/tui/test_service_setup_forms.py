"""TUI service setup form tests."""

from __future__ import annotations

from types import SimpleNamespace
import pytest
from mlox.config import load_service_config_by_id

from mlox.service import AbstractSecretManagerService, ServiceCapability
from mlox.tui.services import setup as service_setup


def test_postgres_setup_spec_materializes_database_name() -> None:
    spec = service_setup.postgres(None, None, SimpleNamespace(name="Postgres"))

    params = spec.params({"database": "analytics"}, None)

    assert params == {"${POSTGRES_DB}": "analytics"}


def test_github_setup_spec_materializes_public_and_private_links() -> None:
    spec = service_setup.github_repo(None, None, SimpleNamespace(name="GitHub"))

    public = spec.params(
        {"owner": "org", "repo": "repo", "private": "false"},
        None,
    )
    private = spec.params(
        {"owner": "org", "repo": "repo", "private": "true"},
        None,
    )

    assert public["${GITHUB_LINK}"] == "https://github.com/org/repo.git"
    assert public["${GITHUB_PRIVATE}"] == "False"
    assert private["${GITHUB_LINK}"] == "git@github.com:org/repo.git"
    assert private["${GITHUB_PRIVATE}"] == "True"


def test_otel_setup_spec_defaults_diagnostic_exporter_to_disabled() -> None:
    spec = service_setup.otel(None, None, SimpleNamespace(name="OpenTelemetry"))
    diagnostic = next(
        field for field in spec.fields if field.name == "diagnostic_exporter"
    )

    assert diagnostic.kind == "select"
    assert diagnostic.default == "false"
    assert diagnostic.options == [
        ("Disabled (recommended)", "false"),
        ("Enabled — high-volume collector output", "true"),
    ]
    assert spec.params({}, None)["${MLOX_OTEL_DIAGNOSTIC_EXPORTER}"] == "false"


@pytest.mark.parametrize("influx_uuid", ["", "influx-uuid"])
def test_otel_setup_instantiates_service_with_destinations(influx_uuid):
    influx = SimpleNamespace(
        name="InfluxDB", uuid="influx-uuid",
        capabilities={ServiceCapability.DATABASE},
        get_influx_env_binding=lambda: pytest.fail("Setup must not copy credentials"),
    )
    infra = SimpleNamespace(services=lambda: [influx])
    spec = service_setup.otel(infra, None)
    selector = next(field for field in spec.fields if field.name == "influx_service_uuid")
    assert ("InfluxDB", "influx-uuid") in selector.options
    values = {field.name: field.default for field in spec.fields}
    values["influx_service_uuid"] = influx_uuid
    params = spec.params(values, infra)
    params.update({
        "${MLOX_USER_HOME}": "/tmp/mlox",
        "${MLOX_AUTO_PORT_GRPC}": "4317",
        "${MLOX_AUTO_PORT_HTTP}": "4318",
        "${MLOX_AUTO_PORT_HEALTH}": "13133",
    })
    config = load_service_config_by_id("otel-0.146.1-docker")
    service = config.instantiate_service(params)
    assert service is not None
    assert service.influx_service_uuid == influx_uuid
    assert service.file_destination is True
    assert service.grafana_cloud_destination is False
    assert service.new_relic_destination is False
    assert all("${" not in str(value) for value in vars(service).values())

    # Literal YAML nulls must also survive generic parameter substitution.
    config.build.params["influx_service_uuid"] = None
    assert config.instantiate_service(params).influx_service_uuid is None


def test_otel_setup_rejects_enabled_provider_without_credentials():
    spec = service_setup.otel(None, None)
    with pytest.raises(ValueError, match="New Relic requires"):
        spec.params({"new_relic_destination": "true"}, None)


def test_mlflow_gateway_setup_spec_uses_registry_secrets() -> None:
    registry = SimpleNamespace(
        uuid="registry-1",
        name="MLflow",
        capabilities={ServiceCapability.MODEL_REGISTRY},
        get_secrets=lambda: {
            "username": "mlflow",
            "password": "pw",
            "service_url": "https://mlflow.test",
        },
    )
    infra = SimpleNamespace(
        services=lambda: [registry],
        get_service_by_uuid=lambda uuid: registry if uuid == registry.uuid else None,
    )
    spec = service_setup.mlflow_gateway(infra, None, SimpleNamespace(name="Gateway"))

    params = spec.params(
        {
            "registry_uuid": "registry-1",
            "requirements_txt": "numpy",
            "cache_max_models": "4",
            "cache_ttl_days": "2",
        },
        infra,
    )

    assert params["${TRACKING_URI}"] == "https://mlflow.test"
    assert params["${TRACKING_USER}"] == "mlflow"
    assert params["${TRACKING_PW}"] == "pw"
    assert params["${GATEWAY_REQUIREMENTS_TXT}"] == "numpy"
    assert params["${MODEL_REGISTRY_UUID}"] == "registry-1"


def test_litellm_external_ollama_setup_spec_uses_ollama_secrets() -> None:
    ollama = SimpleNamespace(
        uuid="ollama-1",
        name="Ollama",
        service_config_id="ollama-0.40.22-docker",
        get_secrets=lambda: {
            "ollama_basic_auth": {
                "username": "admin",
                "password": "s3cr3t",
                "service_url": "https://10.0.0.5:11434",
            }
        },
    )
    infra = SimpleNamespace(
        services=lambda: [ollama],
        get_service_by_uuid=lambda uuid: ollama if uuid == ollama.uuid else None,
    )
    spec = service_setup.litellm_external_ollama(infra, None, SimpleNamespace(name="LiteLLM"))

    assert spec.fields[0].options == [("Ollama (ollama-1)", "ollama-1")]

    params = spec.params(
        {
            "ollama_uuid": "ollama-1",
            "openai_key": "sk-test",
            "ollama_models": "llama3.2:1b, mistral",
        },
        infra,
    )

    assert params["${OPENAI_KEY}"] == "sk-test"
    assert params["${OLLAMA_MODELS}"] == "llama3.2:1b,mistral"
    assert params["${OLLAMA_HOST}"] == "10.0.0.5"
    assert params["${OLLAMA_PORT}"] == "11434"
    assert params["${OLLAMA_USER}"] == "admin"
    assert params["${OLLAMA_PW}"] == "s3cr3t"


def test_managed_tls_gateway_selects_secret_manager_reference() -> None:
    class SecretManager:
        def list_secrets(self, keys_only=False):
            assert keys_only is True
            return {"gateway-tls": None}

    class SecretManagerService(AbstractSecretManagerService):
        uuid = "manager-1"
        name = "OpenBao"
        capabilities = {ServiceCapability.SECRET_MANAGER}

        def get_secret_manager(self, infra):
            return SecretManager()

    registry = SimpleNamespace(
        uuid="registry-1",
        name="MLflow",
        capabilities={ServiceCapability.MODEL_REGISTRY},
        get_secrets=lambda: {
            "username": "mlflow",
            "password": "pw",
            "service_url": "https://mlflow.test",
        },
    )
    manager_service = SecretManagerService()
    services = [registry, manager_service]
    infra = SimpleNamespace(
        services=lambda: services,
        get_service_by_uuid=lambda uuid: next(
            (service for service in services if service.uuid == uuid), None
        ),
    )
    spec = service_setup.mlflow_gateway_managed_tls(
        infra, None, SimpleNamespace(name="Gateway TLS")
    )
    secret_field = next(field for field in spec.fields if field.name == "tls_secret_ref")

    params = spec.params(
        {
            "registry_uuid": "registry-1",
            "requirements_txt": "",
            "cache_max_models": "10",
            "cache_ttl_days": "10",
            "tls_secret_ref": secret_field.options[0][1],
        },
        infra,
    )

    assert secret_field.options[0][0] == "OpenBao / gateway-tls"
    assert all(field.name != "tls_hostname" for field in spec.fields)
    assert params["${TLS_SECRET_MANAGER_UUID}"] == "manager-1"
    assert params["${TLS_SECRET_NAME}"] == "gateway-tls"


def test_catalog_app_selects_managed_tls_secret():
    class SecretManager:
        def list_secrets(self, keys_only=False):
            return {"app-certificate": None}

    class ManagerService(AbstractSecretManagerService):
        uuid = "manager-1"
        name = "OpenBao"

        def get_secret_manager(self, infra):
            return SecretManager()

    infra = SimpleNamespace(services=lambda: [ManagerService()])
    spec = service_setup.catalog_app(infra, None, SimpleNamespace(id="catalog-app-memos-0.31.0-docker", name="Memos"))
    secret = next(field for field in spec.fields if field.name == "tls_secret_ref")
    options = secret.options_loader()
    assert options[0][0] == "OpenBao / app-certificate"
    params = spec.params({"tls_mode": "managed", "tls_secret_ref": options[0][1]}, infra)
    assert params["${APP_TLS_SECRET_MANAGER_UUID}"] == "manager-1"
    assert params["${APP_TLS_SECRET_NAME}"] == "app-certificate"


def test_gcp_setup_spec_exposes_missing_secret_manager_dependency() -> None:
    infra = SimpleNamespace(
        filter_by_group=lambda group: [],
    )

    spec = service_setup.gcp_secret_backed(
        infra,
        None,
        SimpleNamespace(name="GCP Storage"),
    )

    secret_manager = spec.fields[0]
    assert secret_manager.kind == "select"
    assert secret_manager.required is True
    assert secret_manager.options == []


def test_gcp_setup_spec_ignores_secret_managers_without_string_uuid() -> None:
    invalid_manager = SimpleNamespace(
        uuid=False,
        name="Invalid manager",
        service_config_id="openbao-docker",
    )
    valid_manager = SimpleNamespace(
        uuid="manager-1",
        name="Valid manager",
        service_config_id="openbao-docker",
    )
    infra = SimpleNamespace(
        filter_by_group=lambda group: [invalid_manager, valid_manager],
    )

    spec = service_setup.gcp_secret_backed(
        infra,
        None,
        SimpleNamespace(name="GCP Storage"),
    )

    assert spec.fields[0].options == [("Valid manager (manager-)", "manager-1")]


def test_all_builtin_service_configs_have_tui_setup_handlers() -> None:
    expected = {
        "airflow-2.9.2-docker",
        "airflow-3.1.3-docker",
        "dev-terminal-0.1-beta",
        "feast-0.54.0",
        "gcp-bigquery-0.1.0",
        "gcp-secret-manager-0.1.0",
        "gcp-sheets-0.1.0",
        "gcp-storage-0.1.0",
        "github-repo-0.1-beta-docker",
        "headlamp-newest-k3s",
        "influx-3.12.0-core-docker",
        "k8s-dashboard-newest-k3s",
        "kafka-3.7.0-docker",
        "kafka-4.1.0-docker",
        "kubeapps-newest-k3s",
        "kubeflow-1.10.1-k3s",
        "litellm-ollama-1.77.7-docker",
        "litellm-1.113.5-docker",
        "milvus-2.5-docker",
        "minio-release-2025-07-23-docker",
        "mlflow-3.8.1-docker",
        "mlflow-gateway-3.8.1-docker",
        "mlflow-gateway-3.8.1-k3s",
        "mlflow-gateway-3.8.1-k3s-managed-tls",
        "mlflow-mlserver-3.8.1-docker",
        "mlflow-mlserver-3.8.1-k3s",
        "ollama-0.23.3-docker",
        "ollama-0.40.22-docker",
        "openbao-docker",
        "otel-0.146.1-docker",
        "postgres-16-bullseye-docker",
        "redis-8-bookworm-docker",
        "registry-3-docker",
        "repo-deploy-0.1-beta-docker",
        "tsm-0.1-beta",
    }

    assert expected <= set(service_setup.SETUP_HANDLERS)
