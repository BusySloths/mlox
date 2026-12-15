"""TUI setup forms for service templates."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from mlox.service import AbstractSecretManagerService, ServiceCapability
from mlox.tui.template_forms import TemplateFieldSpec, TemplateFormSpec


def no_params(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title=f"Add {getattr(config, 'name', 'Service')}",
        description="This service does not need additional parameters before adding.",
        fields=[],
        submit_label="Add Service",
        materialize=lambda values, infra: {},
    )


def catalog_app(infra, bundle, config=None) -> TemplateFormSpec:
    is_roundcube = str(getattr(config, "id", "")).startswith("catalog-app-roundcube-")
    return TemplateFormSpec(
        title=f"Add {getattr(config, 'name', 'Application')}",
        description="Choose TLS. Let's Encrypt requires public DNS and port 80; managed TLS uses an existing certificate secret.",
        fields=[
            TemplateFieldSpec("tls_mode", "TLS mode", kind="select", default="self-signed", options=[("Self-signed", "self-signed"), ("Let's Encrypt", "letsencrypt"), ("Managed certificate", "managed")]),
            TemplateFieldSpec("hostname", "Public hostname", placeholder="test.mlox.org", visible_when=("tls_mode", "letsencrypt")),
            TemplateFieldSpec("tls_secret_ref", "TLS secret (manager / name)", kind="select", options_loader=lambda: _tls_secret_reference_options(infra), visible_when=("tls_mode", "managed"), help="Secret fields: tls.hostname, tls.crt and tls.key."),
        ] + ([
            TemplateFieldSpec("imap_server", "IMAP server", placeholder="ssl://mail.example.org"),
            TemplateFieldSpec("imap_port", "IMAP port", kind="integer", default="143", min_value=1, max_value=65535),
            TemplateFieldSpec("smtp_server", "SMTP server", placeholder="tls://mail.example.org"),
            TemplateFieldSpec("smtp_port", "SMTP port", kind="integer", default="587", min_value=1, max_value=65535),
        ] if is_roundcube else []),
        submit_label="Add Service",
        materialize=_materialize_catalog_app,
    )


def _materialize_catalog_app(values, infra):
    mode = values.get("tls_mode", "self-signed")
    manager_uuid, secret_name = "", ""
    if mode == "managed":
        manager_uuid, secret_name = json.loads(values["tls_secret_ref"])
    if mode == "letsencrypt":
        from mlox.services.mlflow_gateway.k3s_managed_tls import _valid_hostname
        if not _valid_hostname(values.get("hostname", "").strip().lower().rstrip(".")):
            raise ValueError("Let's Encrypt requires a valid public hostname.")
    return {
            "${APP_TLS_MODE}": mode,
            "${APP_TLS_SECRET_MANAGER_UUID}": manager_uuid,
            "${APP_TLS_SECRET_NAME}": secret_name,
            "${APP_HOSTNAME}": values.get("hostname", "") if mode == "letsencrypt" else "",
            "${APP_IMAP_SERVER}": values.get("imap_server", ""),
            "${APP_SMTP_SERVER}": values.get("smtp_server", ""),
            "${APP_IMAP_PORT}": values.get("imap_port", "143"),
            "${APP_SMTP_PORT}": values.get("smtp_port", "587"),
        }


def github_repo(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add GitHub Repository",
        description="Add a repository service to this bundle. Setup/clone runs later.",
        fields=[
            TemplateFieldSpec("owner", "User or organization"),
            TemplateFieldSpec("repo", "Repository name"),
            TemplateFieldSpec(
                "private",
                "Repository visibility",
                kind="select",
                default="false",
                options=[("Public", "false"), ("Private", "true")],
            ),
            TemplateFieldSpec(
                "host",
                "Git host",
                default="github.com",
                required=False,
                help="github.com or a Forgejo server. Private repositories clone over SSH with a deploy key; for Forgejo enter host:SSH-port.",
            ),
        ],
        submit_label="Add Service",
        materialize=_materialize_github,
    )


def postgres(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add Postgres",
        fields=[
            TemplateFieldSpec("database", "Database name", default="mlox"),
        ],
        submit_label="Add Service",
        materialize=lambda values, infra: {"${POSTGRES_DB}": values["database"]},
    )


def gcp_secret_backed(infra, bundle, config=None) -> TemplateFormSpec:
    managers = _service_options(infra, group="secret-manager")
    return TemplateFormSpec(
        title=f"Add {getattr(config, 'name', 'GCP Service')}",
        description=(
            "Select the secret manager and key that already contains the GCP "
            "service-account JSON."
        ),
        fields=[
            TemplateFieldSpec(
                "secret_manager_uuid",
                "Secret manager",
                kind="select",
                options=managers,
            ),
            TemplateFieldSpec("secret_name", "Secret name"),
        ],
        submit_label="Add Service",
        materialize=lambda values, infra: {
            "${SECRET_MANAGER_UUID}": values["secret_manager_uuid"],
            "${SECRET_NAME}": values["secret_name"],
        },
    )



def _ducklake_params(values, infra):
    import re

    name = values["lake_name"].strip().lower()
    bucket = values["bucket"].strip()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
        raise ValueError("Lake name must start with a letter and contain only lowercase letters, digits and underscores (maximum 48 characters).")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) or ".." in bucket:
        raise ValueError("Enter a valid existing S3 bucket name.")
    schema = f"ducklake_{name}"
    return {
        "${POSTGRES_SERVICE_UUID}": values["postgres_service_uuid"],
        "${STORAGE_SERVICE_UUID}": values["storage_service_uuid"],
        "${DUCKLAKE_DATA_PATH}": f"s3://{bucket}/ducklake/{name}/",
        "${DUCKLAKE_METADATA_SCHEMA}": schema,
        "${DUCKLAKE_CATALOG_NAME}": name,
    }


def ducklake(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add DuckLake",
        description="Select existing services and a bucket. Optionally collect service secrets for remote clients.",
        fields=[
            TemplateFieldSpec("lake_name", "Lake name", placeholder="sales"),
            TemplateFieldSpec("postgres_service_uuid", "PostgreSQL service", kind="select", options=_service_options(infra, config_prefix="postgres-")),
            TemplateFieldSpec("storage_service_uuid", "Object storage service", kind="select", options=_service_options(infra, capability="s3_object_storage")),
            TemplateFieldSpec("bucket", "Existing S3 bucket", placeholder="my-bucket"),
        ],
        submit_label="Add Service",
        materialize=_ducklake_params,
    )

def feast(infra, bundle, config=None) -> TemplateFormSpec:
    redis = _service_options(infra, config_prefix="redis-")
    postgres_services = _service_options(infra, config_prefix="postgres-")
    return TemplateFormSpec(
        title="Add Feast Feature Store",
        description="Feast needs existing Redis and Postgres services.",
        fields=[
            TemplateFieldSpec(
                "project_name",
                "Feast project name",
                default="feast_project",
            ),
            TemplateFieldSpec(
                "online_store_uuid",
                "Online store (Redis)",
                kind="select",
                options=redis,
            ),
            TemplateFieldSpec(
                "offline_store_uuid",
                "Offline store (Postgres)",
                kind="select",
                options=postgres_services,
            ),
        ],
        submit_label="Add Service",
        materialize=lambda values, infra: {
            "${FEAST_PROJECT_NAME}": values["project_name"],
            "${ONLINE_STORE_UUID}": values["online_store_uuid"],
            "${OFFLINE_STORE_UUID}": values["offline_store_uuid"],
        },
    )


def litellm(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add LiteLLM + Ollama",
        fields=[
            TemplateFieldSpec(
                "openai_key",
                "OpenAI key",
                kind="password",
                required=False,
            ),
            TemplateFieldSpec(
                "ollama_models",
                "Ollama models",
                default="llama3.2:1b",
                help="Comma-separated model names.",
            ),
        ],
        submit_label="Add Service",
        materialize=lambda values, infra: {
            "${OPENAI_KEY}": values.get("openai_key", ""),
            "${OLLAMA_MODELS}": _csv(values.get("ollama_models", "")),
        },
    )


def litellm_external_ollama(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add LiteLLM",
        description="Select a separately-deployed Ollama service to serve ollama/* models.",
        fields=[
            TemplateFieldSpec(
                "ollama_uuid",
                "Ollama service",
                kind="select",
                options=_service_options(infra, config_prefix="ollama"),
            ),
            TemplateFieldSpec(
                "openai_key",
                "OpenAI key",
                kind="password",
                required=False,
            ),
            TemplateFieldSpec(
                "ollama_models",
                "Ollama models",
                default="llama3.2:1b",
                help="Comma-separated model names.",
            ),
        ],
        submit_label="Add Service",
        materialize=_materialize_litellm_external_ollama,
    )


def _materialize_litellm_external_ollama(values: dict[str, str], infra) -> dict[str, str]:
    ollama = _service_by_uuid(infra, values["ollama_uuid"])
    secrets = _registry_secrets(ollama)
    parsed = urlsplit(secrets.get("service_url", ""))
    return {
        "${OPENAI_KEY}": values.get("openai_key", ""),
        "${OLLAMA_MODELS}": _csv(values.get("ollama_models", "")),
        "${OLLAMA_HOST}": parsed.hostname or "",
        "${OLLAMA_PORT}": str(parsed.port or ""),
        "${OLLAMA_USER}": secrets.get("username", ""),
        "${OLLAMA_PW}": secrets.get("password", ""),
    }


def ollama(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add Ollama",
        fields=[
            TemplateFieldSpec(
                "ollama_models",
                "Ollama models",
                default="llama3.2:1b",
                help="Comma-separated model names.",
            ),
        ],
        submit_label="Add Service",
        materialize=lambda values, infra: {
            "${OLLAMA_MODELS}": _csv(values.get("ollama_models", "")),
        },
    )


def mlflow_mlserver(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add MLflow MLServer",
        description="Select a registry and enter the model URI/version to serve.",
        fields=[
            TemplateFieldSpec(
                "registry_uuid",
                "Model registry",
                kind="select",
                options=_model_registry_options(infra),
            ),
            TemplateFieldSpec(
                "model_uri",
                "Model URI",
                placeholder="models:/name/version",
            ),
        ],
        submit_label="Add Service",
        materialize=_materialize_mlserver,
    )


def mlflow_gateway(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add MLflow Gateway",
        description="Select a registry and optional runtime/cache settings.",
        fields=[
            TemplateFieldSpec(
                "registry_uuid",
                "Model registry",
                kind="select",
                options=_model_registry_options(infra),
            ),
            TemplateFieldSpec(
                "requirements_txt",
                "Additional requirements.txt",
                kind="multiline",
                required=False,
            ),
            TemplateFieldSpec(
                "cache_max_models",
                "Max cached models",
                kind="integer",
                default="10",
                min_value=1,
            ),
            TemplateFieldSpec(
                "cache_ttl_days",
                "Cache TTL days",
                default="10",
            ),
        ],
        submit_label="Add Service",
        materialize=_materialize_gateway,
    )


def mlflow_gateway_managed_tls(infra, bundle, config=None) -> TemplateFormSpec:
    base = mlflow_gateway(infra, bundle, config)
    return TemplateFormSpec(
        title="Add MLflow Gateway (managed TLS)",
        description=(
            "Select a registry and an existing structured TLS secret containing "
            "tls.hostname, tls.crt, and tls.key."
        ),
        fields=base.fields
        + [
            TemplateFieldSpec(
                "tls_secret_ref",
                "TLS secret (manager / name)",
                kind="select",
                options=_tls_secret_reference_options(infra),
            ),
        ],
        submit_label="Add Service",
        materialize=_materialize_gateway_managed_tls,
    )


def otel(infra, bundle, config=None) -> TemplateFormSpec:
    influx_services = [
        (service.name, str(service.uuid))
        for service in _iter_services(infra)
        if ServiceCapability.DATABASE.value in _capability_names(service)
        and callable(getattr(service, "get_influx_env_binding", None))
    ]
    toggles = [("Disabled", "false"), ("Enabled", "true")]
    return TemplateFormSpec(
        title="Add OpenTelemetry Collector",
        description="Every enabled destination receives metrics, logs, and traces.",
        fields=[
            TemplateFieldSpec(
                "influx_service_uuid", "InfluxDB service", kind="select",
                required=False, options=[("None (disabled)", "")] + influx_services,
                help="Stores only the service UUID; credentials are resolved at setup.",
            ),
            TemplateFieldSpec(
                "file_destination", "Local diagnostic file", kind="select",
                default="true", options=toggles,
            ),
            TemplateFieldSpec(
                "new_relic_destination", "New Relic", kind="select",
                default="false", options=toggles,
            ),
            TemplateFieldSpec("relic_key", "New Relic OTLP key", kind="password", required=False),
            TemplateFieldSpec(
                "relic_endpoint",
                "New Relic OTLP endpoint",
                default="https://otlp.eu01.nr-data.net:4318",
                required=False,
            ),
            TemplateFieldSpec(
                "grafana_cloud_destination", "Grafana Cloud", kind="select",
                default="false", options=toggles,
            ),
            TemplateFieldSpec(
                "grafana_cloud_key",
                "Grafana Cloud authorization header",
                kind="password",
                required=False,
            ),
            TemplateFieldSpec(
                "grafana_cloud_endpoint",
                "Grafana Cloud OTLP endpoint",
                required=False,
            ),
            TemplateFieldSpec(
                "diagnostic_exporter",
                "Detailed diagnostic exporter",
                kind="select",
                default="false",
                required=True,
                options=[
                    ("Disabled (recommended)", "false"),
                    ("Enabled — high-volume collector output", "true"),
                ],
                help=(
                    "Use only while diagnosing collector behaviour. It can produce "
                    "a high volume of container logs."
                ),
            ),
        ],
        submit_label="Add Service",
        materialize=_materialize_otel,
    )


def _materialize_otel(values, infra) -> dict[str, str]:
    for label, flag, endpoint, key in (
        ("New Relic", "new_relic_destination", "relic_endpoint", "relic_key"),
        ("Grafana Cloud", "grafana_cloud_destination", "grafana_cloud_endpoint", "grafana_cloud_key"),
    ):
        if values.get(flag, "false") == "true" and (
            len(values.get(endpoint, "").strip()) < 5
            or len(values.get(key, "").strip()) < 5
        ):
            raise ValueError(f"{label} requires an OTLP endpoint and API key.")
    if not (
        values.get("influx_service_uuid", "")
        or any(values.get(flag, default) == "true" for flag, default in (
            ("file_destination", "true"), ("diagnostic_exporter", "false"),
            ("new_relic_destination", "false"), ("grafana_cloud_destination", "false"),
        ))
    ):
        raise ValueError("At least one OpenTelemetry destination must be enabled.")
    return {
        "${MLOX_OTEL_INFLUX_SERVICE_UUID}": values.get("influx_service_uuid", ""),
        "${MLOX_OTEL_FILE_DESTINATION}": values.get("file_destination", "true"),
        "${MLOX_OTEL_NEW_RELIC_DESTINATION}": values.get(
            "new_relic_destination", "false"
        ),
        "${MLOX_OTEL_GRAFANA_CLOUD_DESTINATION}": values.get(
            "grafana_cloud_destination", "false"
        ),
        "${MLOX_RELIC_KEY}": values.get("relic_key", ""),
        "${MLOX_RELIC_ENDPOINT}": values.get("relic_endpoint", ""),
        "${MLOX_GRAFANA_CLOUD_KEY}": values.get("grafana_cloud_key", ""),
        "${MLOX_GRAFANA_CLOUD_ENDPOINT}": values.get("grafana_cloud_endpoint", ""),
        "${MLOX_OTEL_DIAGNOSTIC_EXPORTER}": values.get("diagnostic_exporter", "false"),
    }


def repo_deploy(infra, bundle, config=None) -> TemplateFormSpec:
    return TemplateFormSpec(
        title="Add Repository Docker Deploy",
        description=(
            "Select an existing repository service and enter the compose file "
            "path relative to the repository root."
        ),
        fields=[
            TemplateFieldSpec(
                "repo_uuid",
                "Repository service",
                kind="select",
                options=_service_options(infra, group="repository"),
            ),
            TemplateFieldSpec(
                "compose_file",
                "Compose file",
                placeholder="docker-compose.yaml",
            ),
            TemplateFieldSpec(
                "deployment_name",
                "Deployment name",
                default="repo-deploy",
            ),
        ],
        submit_label="Add Service",
        materialize=lambda values, infra: {
            "${REPO_DEPLOY_NAME}": values["deployment_name"],
            "${REPO_DEPLOY_REPO_UUID}": values["repo_uuid"],
            "${REPO_DEPLOY_COMPOSE_FILE}": values["compose_file"],
        },
    )


def _materialize_github(values: dict[str, str], infra) -> dict[str, str]:
    owner = values["owner"].strip()
    repo = values["repo"].strip()
    is_private = values.get("private") == "true"
    host = (values.get("host") or "").strip().rstrip("/") or "github.com"
    if is_private:
        link = (
            f"ssh://git@{host}/{owner}/{repo}.git"
            if ":" in host
            else f"git@{host}:{owner}/{repo}.git"
        )
    else:
        link = f"https://{host}/{owner}/{repo}.git"
    return {
        "${GITHUB_LINK}": link,
        "${GITHUB_NAME}": repo,
        "${GITHUB_PRIVATE}": str(is_private),
    }


def _materialize_mlserver(values: dict[str, str], infra) -> dict[str, str]:
    registry = _service_by_uuid(infra, values["registry_uuid"])
    secrets = _registry_secrets(registry)
    return {
        "${MODEL_NAME}": values["model_uri"],
        "${TRACKING_URI}": secrets.get("service_url", ""),
        "${TRACKING_USER}": secrets.get("username", ""),
        "${TRACKING_PW}": secrets.get("password", ""),
        "${MODEL_REGISTRY_UUID}": values["registry_uuid"],
    }


def _materialize_gateway(values: dict[str, str], infra) -> dict[str, str]:
    registry = _service_by_uuid(infra, values["registry_uuid"])
    secrets = _registry_secrets(registry)
    return {
        "${TRACKING_URI}": secrets.get("service_url", ""),
        "${TRACKING_USER}": secrets.get("username", ""),
        "${TRACKING_PW}": secrets.get("password", ""),
        "${GATEWAY_REQUIREMENTS_TXT}": values.get("requirements_txt", ""),
        "${GATEWAY_CACHE_MAX_MODELS}": values.get("cache_max_models", "10"),
        "${GATEWAY_CACHE_TTL_DAYS}": values.get("cache_ttl_days", "10"),
        "${MODEL_REGISTRY_UUID}": values["registry_uuid"],
    }


def _materialize_gateway_managed_tls(
    values: dict[str, str], infra
) -> dict[str, str]:
    params = _materialize_gateway(values, infra)
    manager_uuid, secret_name = json.loads(values["tls_secret_ref"])
    params.update(
        {
            "${TLS_SECRET_MANAGER_UUID}": manager_uuid,
            "${TLS_SECRET_NAME}": secret_name,
        }
    )
    return params


def _tls_secret_reference_options(infra) -> list[tuple[str, str]]:
    options: list[tuple[str, str]] = []
    for service in _iter_services(infra):
        if not isinstance(service, AbstractSecretManagerService):
            continue
        service_uuid = getattr(service, "uuid", "")
        if not isinstance(service_uuid, str) or not service_uuid:
            continue
        try:
            manager = service.get_secret_manager(infra)
            names = sorted(manager.list_secrets(keys_only=True))
        except Exception:
            continue
        options.extend(
            (
                f"{service.name} / {name}",
                json.dumps([service_uuid, str(name)]),
            )
            for name in names
        )
    return options


def _model_registry_options(infra) -> list[tuple[str, str]]:
    return _service_options(infra, capability=ServiceCapability.MODEL_REGISTRY.value)


def _service_options(
    infra,
    *,
    group: str | None = None,
    capability: str | None = None,
    config_prefix: str | None = None,
) -> list[tuple[str, str]]:
    services = list(_iter_services(infra))
    if group and hasattr(infra, "filter_by_group"):
        try:
            services = list(infra.filter_by_group(group))
        except Exception:
            services = []
    if capability:
        services = [
            service
            for service in services
            if capability in _capability_names(service)
        ]
    if config_prefix:
        services = [
            service
            for service in services
            if str(getattr(service, "service_config_id", "")).startswith(config_prefix)
        ]
    options: list[tuple[str, str]] = []
    for service in services:
        service_uuid = getattr(service, "uuid", "")
        if not isinstance(service_uuid, str) or not service_uuid:
            continue
        options.append((f"{service.name} ({service_uuid[:8]})", service_uuid))
    return options


def _iter_services(infra):
    if not infra:
        return []
    services = getattr(infra, "services", None)
    if callable(services):
        return list(services())
    return [
        service
        for bundle in getattr(infra, "bundles", []) or []
        for service in getattr(bundle, "services", []) or []
    ]


def _service_by_uuid(infra, service_uuid: str):
    getter = getattr(infra, "get_service_by_uuid", None)
    if callable(getter):
        return getter(service_uuid)
    for service in _iter_services(infra):
        if getattr(service, "uuid", None) == service_uuid:
            return service
    return None


def _registry_secrets(registry) -> dict[str, Any]:
    get_secrets = getattr(registry, "get_secrets", None)
    if not callable(get_secrets):
        return {}
    secrets = get_secrets() or {}
    if "service_url" in secrets:
        return secrets
    for value in secrets.values():
        if isinstance(value, dict) and "service_url" in value:
            return value
    return {}


def _capability_names(service) -> set[str]:
    return {
        capability.value if hasattr(capability, "value") else str(capability)
        for capability in getattr(service, "capabilities", set()) or []
    }


def _csv(value: str) -> str:
    return ",".join(item.strip() for item in value.split(",") if item.strip())


SETUP_HANDLERS = {
    "docker-proxy-1-docker": no_params,
    "docker-proxy-1.0.0-docker": no_params,
    "catalog-app-memos-0.31.0-docker": catalog_app,
    "catalog-app-etherpad-2.6.1-docker": catalog_app,
    "catalog-app-wikijs-2.5.306-docker": catalog_app,
    "catalog-app-roundcube-1.6.11-docker": catalog_app,
    "forgejo-17.0.2-docker": catalog_app,
    "hedgedoc-1.12.3-docker": catalog_app,
    "airflow-2.9.2-docker": no_params,
    "airflow-3.1.3-docker": no_params,
    "dev-terminal-0.1-beta": no_params,
    "ducklake-1.1-connector": ducklake,
    "feast-0.54.0": feast,
    "gcp-bigquery-0.1.0": gcp_secret_backed,
    "gcp-secret-manager-0.1.0": gcp_secret_backed,
    "gcp-sheets-0.1.0": gcp_secret_backed,
    "gcp-storage-0.1.0": gcp_secret_backed,
    "github-repo-0.1-beta-docker": github_repo,
    "headlamp-newest-k3s": no_params,
    "influx-3.12.0-core-docker": no_params,
    "k8s-dashboard-newest-k3s": no_params,
    "kafka-3.7.0-docker": no_params,
    "kafka-4.1.0-docker": no_params,
    "kubeapps-newest-k3s": no_params,
    "kubeflow-1.10.1-k3s": no_params,
    "litellm-ollama-1.77.7-docker": litellm,
    "litellm-1.113.5-docker": litellm_external_ollama,
    "milvus-2.5-docker": no_params,
    "minio-release-2025-07-23-docker": no_params,
    "mlflow-3.8.1-docker": no_params,
    "mlflow-gateway-3.8.1-docker": mlflow_gateway,
    "mlflow-gateway-3.8.1-k3s": mlflow_gateway,
    "mlflow-gateway-3.8.1-k3s-managed-tls": mlflow_gateway_managed_tls,
    "mlflow-mlserver-3.8.1-docker": mlflow_mlserver,
    "mlflow-mlserver-3.8.1-k3s": mlflow_mlserver,
    "ollama-0.23.3-docker": ollama,
    "ollama-0.40.22-docker": ollama,
    "openbao-docker": no_params,
    "otel-0.146.1-docker": otel,
    "postgres-16-bullseye-docker": postgres,
    "redis-8-bookworm-docker": no_params,
    "registry-3-docker": no_params,
    "repo-deploy-0.1-beta-docker": repo_deploy,
    "tsm-0.1-beta": no_params,
}
