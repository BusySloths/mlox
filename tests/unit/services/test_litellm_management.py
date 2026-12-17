from types import SimpleNamespace

from mlox.application.use_cases import litellm
from mlox.services.litellm.client import build_ollama_litellm_params


class FakeClient:
    def __init__(self, address, api_key, **kwargs):
        self.address = address
        self.api_key = api_key
        self.added: list[tuple[str, dict]] = []
        self.deleted: list[str] = []

    def list_models(self):
        return [
            {
                "model_name": "tinyllama",
                "litellm_params": {
                    "model": "ollama/tinyllama",
                    "api_base": "https://10.0.0.5:11434",
                },
                "model_info": {"id": "model-1"},
            }
        ]

    def add_model(self, model_name, litellm_params):
        self.added.append((model_name, litellm_params))
        return {"model_id": "model-2"}

    def delete_model(self, model_id):
        self.deleted.append(model_id)
        return {}


def make_litellm_service():
    return SimpleNamespace(
        service_urls={"Service": "https://litellm.example:4000"},
        service_url="",
        api_key="master-key",
    )


def make_ollama_service(uuid="ollama-1", config_id="ollama-0.40.22-docker", models=None):
    return SimpleNamespace(
        uuid=uuid,
        name="Ollama",
        service_config_id=config_id,
        ollama_models=models if models is not None else ["tinyllama"],
        get_secrets=lambda: {
            "ollama_basic_auth": {
                "username": "admin",
                "password": "s3cr3t",
                "service_url": "https://10.0.0.5:11434",
            }
        },
    )


def test_build_ollama_litellm_params_includes_basic_auth_and_ssl_verify():
    params = build_ollama_litellm_params("10.0.0.5", "11434", "admin", "s3cr3t")
    assert params["api_base"] == "https://10.0.0.5:11434"
    assert params["ssl_verify"] is False
    assert params["extra_headers"]["Authorization"].startswith("Basic ")


def test_build_ollama_litellm_params_without_credentials_omits_auth_header():
    params = build_ollama_litellm_params("10.0.0.5", "")
    assert params["api_base"] == "https://10.0.0.5"
    assert "extra_headers" not in params


def test_list_models_returns_models_from_client(monkeypatch):
    monkeypatch.setattr(litellm, "LiteLLMClient", FakeClient)
    result = litellm.list_models(make_litellm_service())
    assert result.success
    assert result.data["models"][0]["model_name"] == "tinyllama"


def test_list_models_reports_client_failure(monkeypatch):
    class BrokenClient(FakeClient):
        def list_models(self):
            raise RuntimeError("unreachable")

    monkeypatch.setattr(litellm, "LiteLLMClient", BrokenClient)
    result = litellm.list_models(make_litellm_service())
    assert not result.success
    assert "unreachable" in result.message


def test_list_ollama_services_filters_by_config_prefix():
    ollama = make_ollama_service()
    other = SimpleNamespace(uuid="pg-1", name="Postgres", service_config_id="postgres-16-bullseye-docker")
    bundle = SimpleNamespace(services=[ollama, other])
    infra = SimpleNamespace(bundles=[bundle])

    options = litellm.list_ollama_services(infra)

    assert options == [("Ollama (ollama-1)", "ollama-1")]


def test_list_models_for_ollama_service_dedupes_and_preserves_order():
    ollama = make_ollama_service(models=["llama3", "llama3", "mistral"])
    bundle = SimpleNamespace(services=[ollama])
    infra = SimpleNamespace(bundles=[bundle])

    options = litellm.list_models_for_ollama_service(infra, "ollama-1")

    assert options == [("llama3", "llama3"), ("mistral", "mistral")]


def test_list_models_for_ollama_service_returns_empty_for_unknown_service():
    infra = SimpleNamespace(bundles=[])
    assert litellm.list_models_for_ollama_service(infra, "missing") == []


def test_add_ollama_model_builds_authenticated_params(monkeypatch):
    monkeypatch.setattr(litellm, "LiteLLMClient", FakeClient)
    ollama = make_ollama_service()
    bundle = SimpleNamespace(services=[ollama])
    infra = SimpleNamespace(bundles=[bundle])
    service = make_litellm_service()

    result = litellm.add_ollama_model(
        infra, service, model_name="tinyllama", ollama_uuid="ollama-1"
    )

    assert result.success
    assert "tinyllama" in result.message


def test_add_ollama_model_rejects_unknown_ollama_service():
    infra = SimpleNamespace(bundles=[])
    result = litellm.add_ollama_model(
        infra, make_litellm_service(), model_name="tinyllama", ollama_uuid="missing"
    )
    assert not result.success


def test_add_ollama_model_rejects_blank_model_name():
    ollama = make_ollama_service()
    bundle = SimpleNamespace(services=[ollama])
    infra = SimpleNamespace(bundles=[bundle])
    result = litellm.add_ollama_model(
        infra, make_litellm_service(), model_name="  ", ollama_uuid="ollama-1"
    )
    assert not result.success


def test_remove_model_calls_client_delete(monkeypatch):
    monkeypatch.setattr(litellm, "LiteLLMClient", FakeClient)
    result = litellm.remove_model(make_litellm_service(), "model-1")
    assert result.success


def test_remove_model_requires_an_id():
    result = litellm.remove_model(make_litellm_service(), "")
    assert not result.success


def test_gateway_registry_contract_and_live_models(monkeypatch):
    from mlox.contracts.services import AbstractModelRegistryService, ServiceCapability
    from mlox.services.litellm.docker import LiteLLMDockerService

    service = object.__new__(LiteLLMDockerService)
    service.state = "running"
    client = FakeClient("", "")
    monkeypatch.setattr(service, "_client", lambda: client)

    assert isinstance(service, AbstractModelRegistryService)
    assert ServiceCapability.MODEL_REGISTRY in service.capabilities
    assert ServiceCapability.MODEL_SERVER in service.capabilities
    assert service.get_registry() is service
    expected = [{
        "name": "tinyllama", "version": "-", "type": "LiteLLM",
        "status": "running", "model_uri": "ollama/tinyllama",
    }]
    assert service.list_models() == expected
    assert service.list_supported_models() == expected
    assert service.list_models(filter="llama") == expected
    assert service.list_models(filter="missing") == []
    assert service.list_models(filter="") == expected
    assert service.is_model("tinyllama")
    monkeypatch.setattr(client, "list_models", lambda: [])
    assert service.list_models() == []
    assert not service.is_model("tinyllama")


def test_gateway_registry_handles_unreachable_gateway(monkeypatch):
    from mlox.services.litellm.docker import LiteLLMDockerService

    service = object.__new__(LiteLLMDockerService)

    def unavailable():
        raise RuntimeError("unreachable")

    monkeypatch.setattr(service, "_client", unavailable)
    assert service.list_models() == []
    assert service.list_supported_models() == []


def test_gateway_is_discoverable_as_registry_and_server():
    from mlox.config import load_all_service_configs
    from mlox.services.litellm.docker import LiteLLMDockerService
    from mlox.tui.services.setup import _model_registry_options

    config = next(c for c in load_all_service_configs(include_plugins=False)
                  if c.id == "litellm-1.113.5-docker")
    assert {"model_registry", "model_server"} <= config.service_capabilities()
    assert {"model-registry", "model-server"} <= config.groups.keys()
    service = object.__new__(LiteLLMDockerService)
    service.uuid = "gateway-1"
    service.name = "Gateway"
    infra = SimpleNamespace(bundles=[SimpleNamespace(services=[service])])
    assert _model_registry_options(infra) == [("Gateway (gateway-)", "gateway-1")]


def test_gateway_endpoint_nests_under_its_own_registry(monkeypatch):
    from mlox.application.use_cases.models import describe_model_operations
    from mlox.config import load_all_service_configs
    from mlox.infra import Infrastructure
    from mlox.tui.screens.dashboard.models_panel import ModelsPanel

    configs = {config.id: config for config in load_all_service_configs(include_plugins=False)}
    service = configs["litellm-1.113.5-docker"].instantiate_service({})
    assert service is not None
    service.uuid = "gateway-1"
    service.name = "Gateway"
    service.state = "running"
    service.service_urls = {"Service": "https://gateway.example"}
    service.service_config_id = "litellm-1.113.5-docker"
    monkeypatch.setattr(service, "_client", lambda: FakeClient("", ""))
    infra = Infrastructure()
    infra.configs = configs
    infra.bundles = [SimpleNamespace(services=[service])]
    assert infra.filter_by_group("model-registry") == [service]
    assert infra.filter_by_group("model-server") == [service]

    result = describe_model_operations(infra)

    assert result.success
    assert [row["id"] for row in result.data["registries"]] == [service.uuid]
    endpoints = result.data["endpoints"]
    assert len(endpoints) == 1
    assert endpoints[0]["registry_id"] == service.uuid
    assert result.data["models_by_endpoint"][service.uuid][0]["name"] == "tinyllama"

    # Exercise the panel's selection filter with the application result.
    populated = []
    selected = []
    panel = SimpleNamespace(
        _endpoints=endpoints, _endpoint_ids=[service.uuid],
        _populate_endpoints=populated.extend, _select_endpoint=selected.append,
    )
    ModelsPanel._select_registry(panel, service.uuid)
    assert populated == endpoints
    assert selected == [service.uuid]
