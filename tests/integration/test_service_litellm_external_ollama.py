"""Integration tests for LiteLLM + a standalone Ollama, wired post-deploy.

``litellm-1.113.5-docker`` ships with no models and no Ollama connection
params at creation time. An operator adds an Ollama-served model (or any
other model) afterwards through LiteLLM's own Admin API - here exercised via
``mlox.application.use_cases.litellm``, the same path the TUI's LiteLLM
settings tab uses.
"""

import logging

import pytest
import requests

from mlox.application.use_cases.litellm import add_ollama_model, list_models, remove_model
from mlox.config import get_stacks_path, load_config
from mlox.infra import Bundle, Infrastructure
from tests.integration.conftest import wait_for_service_ready
from tests.integration.helpers import add_service, prepare_service

pytestmark = pytest.mark.integration

logger = logging.getLogger(__name__)
requests.packages.urllib3.disable_warnings()  # type: ignore[attr-defined]


@pytest.fixture(scope="module")
def install_standalone_ollama(ubuntu_docker_server, request):
    infra = Infrastructure()
    bundle = Bundle(name=ubuntu_docker_server.ip, server=ubuntu_docker_server)
    infra.bundles.append(bundle)

    config = load_config(get_stacks_path(), "/ollama", "mlox.ollama.0.40.22.yaml")
    params = {"${OLLAMA_MODELS}": ["tinyllama"]}

    bundle_added = add_service(infra, ubuntu_docker_server.ip, config, params=params)
    if not bundle_added:
        pytest.skip("Failed to add Ollama service from config")

    service = bundle_added.services[-1]
    prepare_service(request, infra, bundle_added, service)

    status = wait_for_service_ready(service, bundle_added, retries=60, interval=10)
    assert status.get("status") == "running", status

    yield infra, bundle_added, service


@pytest.fixture(scope="module")
def install_litellm(ubuntu_docker_server, request, install_standalone_ollama):
    infra, _, _ = install_standalone_ollama

    bundle = Bundle(name=ubuntu_docker_server.ip, server=ubuntu_docker_server)
    infra.bundles.append(bundle)

    config = load_config(get_stacks_path(), "/litellm", "mlox.litellm.1.113.5.yaml")

    bundle_added = add_service(infra, ubuntu_docker_server.ip, config, params={})
    if not bundle_added:
        pytest.skip("Failed to add LiteLLM service from config")

    service = bundle_added.services[-1]
    prepare_service(request, infra, bundle_added, service)

    status = wait_for_service_ready(service, bundle_added, retries=60, interval=10)
    assert status.get("status") == "running", status

    yield infra, bundle_added, service


def test_litellm_has_no_bundled_ollama_container(install_litellm):
    _, _, service = install_litellm
    assert "Ollama" not in service.compose_service_names


def test_litellm_starts_with_no_models(install_litellm):
    infra, _, service = install_litellm
    result = list_models(service)
    assert result.success
    assert result.data["models"] == []


def test_add_and_remove_ollama_model_through_the_admin_api(install_litellm, install_standalone_ollama):
    infra, _, service = install_litellm
    _, _, ollama_service = install_standalone_ollama

    add_result = add_ollama_model(
        infra, service, model_name="tinyllama", ollama_uuid=ollama_service.uuid
    )
    assert add_result.success, add_result.message

    listed = list_models(service)
    assert listed.success
    names = [entry.get("model_name") for entry in listed.data["models"]]
    assert "tinyllama" in names

    model_id = next(
        entry["model_info"]["id"]
        for entry in listed.data["models"]
        if entry.get("model_name") == "tinyllama"
    )
    remove_result = remove_model(service, model_id)
    assert remove_result.success, remove_result.message

    listed_after = list_models(service)
    names_after = [entry.get("model_name") for entry in listed_after.data["models"]]
    assert "tinyllama" not in names_after


def test_litellm_chat_completion_is_served_by_the_external_ollama(
    install_litellm, install_standalone_ollama
):
    infra, _, service = install_litellm
    _, _, ollama_service = install_standalone_ollama

    add_result = add_ollama_model(
        infra, service, model_name="tinyllama", ollama_uuid=ollama_service.uuid
    )
    assert add_result.success, add_result.message

    response = requests.post(
        f"{service.service_urls['Service'].rstrip('/')}/chat/completions",
        headers={
            "Authorization": f"Bearer {service.api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": "tinyllama",
            "messages": [{"role": "user", "content": "Say hello in one word."}],
        },
        verify=False,
        timeout=120,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["choices"][0]["message"]["content"]
