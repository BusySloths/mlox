from tests.integration.helpers import add_service, prepare_service

"""Integration tests for standalone Ollama service."""

import logging

import pytest
import requests

from mlox.config import get_stacks_path, load_config
from mlox.infra import Bundle, Infrastructure
from tests.integration.conftest import wait_for_service_ready

pytestmark = pytest.mark.integration

logger = logging.getLogger(__name__)
requests.packages.urllib3.disable_warnings()  # type: ignore[attr-defined]


@pytest.fixture(
    scope="module",
    params=["mlox.ollama.0.23.3.yaml", "mlox.ollama.0.40.22.yaml"],
    ids=["0.23.3", "0.40.22"],
)
def install_ollama_service(ubuntu_docker_server, request):
    """Install and start the standalone Ollama service on the provided server."""
    infra = Infrastructure()
    bundle = Bundle(name=ubuntu_docker_server.ip, server=ubuntu_docker_server)
    infra.bundles.append(bundle)

    config = load_config(get_stacks_path(), "/ollama", request.param)
    params = {"${OLLAMA_MODELS}": []}

    bundle_added = add_service(infra, ubuntu_docker_server.ip, config, params=params)
    if not bundle_added:
        pytest.skip("Failed to add Ollama service from config")

    service = bundle_added.services[-1]

    prepare_service(request, infra, bundle_added, service)

    status = wait_for_service_ready(service, bundle_added, retries=12, interval=5)
    assert status.get("status") == "running", status

    yield bundle_added, service


def test_ollama_service_is_running(install_ollama_service):
    bundle, service = install_ollama_service
    status = wait_for_service_ready(service, bundle, retries=30, interval=10)
    assert status.get("status") == "running"


def test_ollama_tags_requires_auth_and_works_with_auth(install_ollama_service):
    _, service = install_ollama_service
    host = service.service_url.split("//", 1)[1].split(":", 1)[0]

    unauthenticated = requests.get(
        f"{service.service_url}/api/tags",
        headers={"Host": host},
        verify=False,
        timeout=30,
    )
    assert unauthenticated.status_code == 401

    authenticated = requests.get(
        f"{service.service_url}/api/tags",
        auth=(service.user, service.pw),
        headers={"Host": host},
        verify=False,
        timeout=30,
    )
    assert authenticated.status_code == 200
    assert "models" in authenticated.json()
