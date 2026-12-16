"""Model-management operations for a running LiteLLM gateway service."""
from __future__ import annotations

from typing import Any, Dict, List, Tuple
from urllib.parse import urlsplit

from mlox.application.result import OperationResult
from mlox.services.litellm.client import LiteLLMClient, build_ollama_litellm_params


def _client(service: Any) -> LiteLLMClient:
    address = (getattr(service, "service_urls", {}) or {}).get(
        "Service", ""
    ) or getattr(service, "service_url", "")
    return LiteLLMClient(address=str(address), api_key=str(getattr(service, "api_key", "")))


def _iter_services(infra) -> List[Any]:
    return [
        candidate
        for bundle in getattr(infra, "bundles", []) or []
        for candidate in getattr(bundle, "services", []) or []
    ]


def list_models(service: Any) -> OperationResult:
    """Load the gateway's current model list via its Admin API."""
    try:
        models = _client(service).list_models()
    except Exception as exc:
        return OperationResult(False, 1, f"Could not load models: {exc}")
    return OperationResult(True, 0, "Models loaded.", {"models": models})


def list_ollama_services(infra: Any) -> List[Tuple[str, str]]:
    """Ollama services in the project, as (label, uuid) options for an 'add model' picker."""
    options: List[Tuple[str, str]] = []
    for candidate in _iter_services(infra):
        if not str(getattr(candidate, "service_config_id", "")).startswith("ollama"):
            continue
        service_uuid = getattr(candidate, "uuid", "")
        if isinstance(service_uuid, str) and service_uuid:
            options.append((f"{candidate.name} ({service_uuid[:8]})", service_uuid))
    return options


def list_models_for_ollama_service(infra: Any, ollama_uuid: str) -> List[Tuple[str, str]]:
    """Models already pulled on the selected Ollama service, for a model-name picker.

    Reads ``ollama_models`` directly (no network call - the standalone
    Ollama service already tracks this locally) so the dropdown only ever
    offers names that actually exist, instead of a free-text field an
    operator can mistype (e.g. "minilm" instead of "all-minilm").
    """
    ollama = next(
        (c for c in _iter_services(infra) if getattr(c, "uuid", None) == ollama_uuid),
        None,
    )
    if ollama is None:
        return []
    models = getattr(ollama, "ollama_models", None) or []
    return [(model, model) for model in dict.fromkeys(models)]


def add_ollama_model(
    infra: Any, service: Any, *, model_name: str, ollama_uuid: str
) -> OperationResult:
    """Register an ``ollama/<model_name>`` entry served by the selected Ollama service.

    Reads the target Ollama service's connection secrets (host/port/BasicAuth)
    the same way ``LiteLLMDockerService`` does at creation time, so a model
    added later through this path is authenticated identically.
    """
    ollama = next(
        (c for c in _iter_services(infra) if getattr(c, "uuid", None) == ollama_uuid),
        None,
    )
    if ollama is None:
        return OperationResult(False, 1, "Selected Ollama service was not found.")

    get_secrets = getattr(ollama, "get_secrets", None)
    secrets: Dict[str, Any] = (get_secrets() if callable(get_secrets) else {}) or {}
    secrets = secrets.get("ollama_basic_auth", secrets)
    parsed = urlsplit(str(secrets.get("service_url", "")))
    if not parsed.hostname:
        return OperationResult(False, 1, "Selected Ollama service has no reachable URL yet.")

    model_name = model_name.strip()
    if not model_name:
        return OperationResult(False, 2, "Enter a model name.")

    litellm_params: Dict[str, Any] = {
        "model": f"ollama/{model_name}",
        **build_ollama_litellm_params(
            parsed.hostname,
            parsed.port or "",
            str(secrets.get("username", "")),
            str(secrets.get("password", "")),
        ),
    }
    try:
        _client(service).add_model(model_name, litellm_params)
    except Exception as exc:
        return OperationResult(False, 3, f"Could not add model: {exc}")
    return OperationResult(True, 0, f"Model '{model_name}' added.")


def remove_model(service: Any, model_id: str) -> OperationResult:
    """Remove a model entry by its db id."""
    if not model_id:
        return OperationResult(False, 1, "Selected model has no id to remove.")
    try:
        _client(service).delete_model(model_id)
    except Exception as exc:
        return OperationResult(False, 2, f"Could not remove model: {exc}")
    return OperationResult(True, 0, "Model removed.")
