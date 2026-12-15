"""Integration tests for the decoupled LiteLLM + standalone Ollama pairing.

``litellm-1.113.5-docker`` ships no embedded Ollama container. It is
configured with the connection details (host, port, BasicAuth user/password)
of a separately-deployed standalone Ollama service, exactly as an operator
would wire the two together via the TUI's "Ollama service" selector.
"""

import logging

import pytest
import requests

from mlox.config import get_stacks_path, load_config
from mlox.infra import Bundle, Infrastructure
from tests.integration.conftest import wait_for_service_ready
from tests.integration.helpers import add_service, prepare_service, remove_service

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

    yield bundle_added, service


@pytest.fixture(scope="module")
def install_litellm_with_external_ollama(ubuntu_docker_server, request, install_standalone_ollama):
    _, ollama_service = install_standalone_ollama
    host = ollama_service.service_url.split("//", 1)[1].split(":", 1)[0]

    infra = Infrastructure()
    bundle = Bundle(name=ubuntu_docker_server.ip, server=ubuntu_docker_server)
    infra.bundles.append(bundle)

    config = load_config(get_stacks_path(), "/litellm", "mlox.litellm.1.113.5.yaml")
    params = {
        "${OLLAMA_MODELS}": ["tinyllama"],
        "${OLLAMA_HOST}": host,
        "${OLLAMA_PORT}": str(ollama_service.port),
        "${OLLAMA_USER}": ollama_service.user,
        "${OLLAMA_PW}": ollama_service.pw,
    }

    bundle_added = add_service(infra, ubuntu_docker_server.ip, config, params=params)
    if not bundle_added:
        pytest.skip("Failed to add LiteLLM service from config")

    service = bundle_added.services[-1]
    prepare_service(request, infra, bundle_added, service)

    status = wait_for_service_ready(service, bundle_added, retries=60, interval=10)
    assert status.get("status") == "running", status

    yield bundle_added, service


def test_litellm_has_no_bundled_ollama_container(install_litellm_with_external_ollama):
    _, service = install_litellm_with_external_ollama
    assert "Ollama" not in service.compose_service_names


def test_litellm_chat_completion_is_served_by_the_external_ollama(
    install_litellm_with_external_ollama,
):
    _, service = install_litellm_with_external_ollama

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


def test_litellm_multiple_models_selection(ubuntu_docker_server, install_standalone_ollama):
    """Config-only: multiple models are threaded through without spinning up."""
    _, ollama_service = install_standalone_ollama
    host = ollama_service.service_url.split("//", 1)[1].split(":", 1)[0]

    infra = Infrastructure()
    bundle = Bundle(name=ubuntu_docker_server.ip, server=ubuntu_docker_server)
    infra.bundles.append(bundle)

    config = load_config(get_stacks_path(), "/litellm", "mlox.litellm.1.113.5.yaml")
    params = {
        "${OLLAMA_MODELS}": ["tinyllama", "qwen2.5:0.5b"],
        "${OLLAMA_HOST}": host,
        "${OLLAMA_PORT}": str(ollama_service.port),
        "${OLLAMA_USER}": ollama_service.user,
        "${OLLAMA_PW}": ollama_service.pw,
    }

    bundle_added = add_service(infra, ubuntu_docker_server.ip, config, params=params)
    if not bundle_added:
        pytest.skip("Failed to add LiteLLM service from config")

    service = bundle_added.services[-1]

    assert "tinyllama" in service.ollama_models
    assert "qwen2.5:0.5b" in service.ollama_models
    assert service.ollama_host == host

    result = remove_service(infra, service.name)
    if not result.success:
        logger.warning("Failed to remove service via application logic: %s", result.message)


def test_litellm_no_models_selection(ubuntu_docker_server, install_standalone_ollama):
    """Config-only: an empty model selection is accepted without spinning up."""
    _, ollama_service = install_standalone_ollama
    host = ollama_service.service_url.split("//", 1)[1].split(":", 1)[0]

    infra = Infrastructure()
    bundle = Bundle(name=ubuntu_docker_server.ip, server=ubuntu_docker_server)
    infra.bundles.append(bundle)

    config = load_config(get_stacks_path(), "/litellm", "mlox.litellm.1.113.5.yaml")
    params = {
        "${OLLAMA_MODELS}": [],
        "${OLLAMA_HOST}": host,
        "${OLLAMA_PORT}": str(ollama_service.port),
        "${OLLAMA_USER}": ollama_service.user,
        "${OLLAMA_PW}": ollama_service.pw,
    }

    bundle_added = add_service(infra, ubuntu_docker_server.ip, config, params=params)
    if not bundle_added:
        pytest.skip("Failed to add LiteLLM service from config")

    service = bundle_added.services[-1]

    assert isinstance(service.ollama_models, list)
    assert len(service.ollama_models) == 0

    result = remove_service(infra, service.name)
    if not result.success:
        logger.warning("Failed to remove service via application logic: %s", result.message)
