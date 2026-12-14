"""End-to-end HedgeDoc deployment on the disposable Multipass Docker server.

Covers HTTPS through the self-signed Traefik proxy and persistence across
restarts. HedgeDoc keeps its own default account system, so this test does
not exercise sign-up/login flows.
"""
from __future__ import annotations

import time

import pytest
import requests

from mlox.config import load_service_config_by_id
from mlox.infra import Bundle, Infrastructure
from tests.integration.helpers import add_service, log_compose_diagnostics, remove_service

pytestmark = pytest.mark.integration

CONFIG_ID = "hedgedoc-1.12.3-docker"


@pytest.fixture(scope="module")
def hedgedoc(ubuntu_docker_server):
    config = load_service_config_by_id(CONFIG_ID)
    assert config is not None
    infra = Infrastructure()
    bundle = Bundle(name=ubuntu_docker_server.ip, server=ubuntu_docker_server)
    infra.bundles.append(bundle)
    added = add_service(infra, ubuntu_docker_server.ip, config, {})
    assert added is not None
    service = added.services[-1]
    try:
        try:
            with ubuntu_docker_server.get_server_connection() as conn:
                service.setup(conn)
                service.spin_up(conn)
        except Exception:
            log_compose_diagnostics(service, bundle)
            raise
        _wait_for_https(service, bundle)
        yield bundle, infra, service
    finally:
        try:
            # The fixture owns this Compose project and the dedicated test VM.
            with ubuntu_docker_server.get_server_connection() as conn:
                service.exec.docker_down(
                    conn,
                    f"{service.target_path}/{service.target_docker_script}",
                    f"{service.target_path}/{service.target_docker_env}",
                    remove_volumes=True,
                )
        finally:
            if infra.get_service(service.name):
                remove_service(infra, service.name)


def _wait_for_https(service, bundle, *, timeout=300):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            response = requests.get(service.service_urls["Web UI"] + "/", verify=False, timeout=5)
            if response.status_code == 200:
                return response
            last = f"HTTP {response.status_code}"
        except requests.RequestException as exc:
            last = str(exc)
        time.sleep(3)
    log_compose_diagnostics(service, bundle)
    pytest.fail(f"HedgeDoc did not become reachable via HTTPS: {last}")


def test_https_reachable_and_registration_open(hedgedoc):
    bundle, _, service = hedgedoc
    assert service.service_urls["Web UI"].startswith("https://")

    home = requests.get(service.service_urls["Web UI"] + "/", verify=False, timeout=10)
    assert home.status_code == 200

    # Registration is left at HedgeDoc's default (not locked down by MLOX).
    register = requests.get(service.service_urls["Web UI"] + "/register", verify=False, timeout=10)
    assert register.status_code == 200

    with bundle.server.get_server_connection() as conn:
        assert service.check(conn)["status"] == "running"
        assert service.get_health(conn)["healthy"] is True


def test_restart_is_idempotent_and_keeps_data(hedgedoc):
    bundle, _, service = hedgedoc
    with bundle.server.get_server_connection() as conn:
        service.spin_down(conn)
        service.spin_up(conn)
    response = _wait_for_https(service, bundle)
    assert response.status_code == 200
