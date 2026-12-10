"""End-to-end Forgejo deployment on the disposable Multipass Docker server.

Covers HTTPS through the self-signed Traefik proxy, the locked installer with a
pre-created administrator, persistence across restarts, and cloning a private
Forgejo repository over SSH with the GitHub repository service's deploy key.
"""
from __future__ import annotations

import time
import uuid

import pytest
import requests

from mlox.config import get_stacks_path, load_config, load_service_config_by_id
from mlox.infra import Bundle, Infrastructure
from tests.integration.helpers import add_service, log_compose_diagnostics, remove_service

pytestmark = pytest.mark.integration

CONFIG_ID = "forgejo-17.0.2-docker"


@pytest.fixture(scope="module")
def forgejo(ubuntu_docker_server):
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


def _api(service, path):
    return service.service_urls["Web UI"].rstrip("/") + "/api/v1" + path


def _auth(service):
    creds = service.get_secrets()["forgejo_admin_credentials"]
    return creds["username"], creds["password"]


def _wait_for_https(service, bundle, *, timeout=300):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            # /api/v1/* requires sign-in (REQUIRE_SIGNIN_VIEW); healthz is public.
            response = requests.get(service.service_urls["Web UI"] + "/api/healthz", verify=False, timeout=5)
            if response.status_code == 200:
                return response
            last = f"HTTP {response.status_code}"
        except requests.RequestException as exc:
            last = str(exc)
        time.sleep(3)
    log_compose_diagnostics(service, bundle)
    pytest.fail(f"Forgejo did not become reachable via HTTPS: {last}")


def test_https_admin_login_and_private_by_default(forgejo):
    bundle, _, service = forgejo
    assert service.service_urls["Web UI"].startswith("https://")

    me = requests.get(_api(service, "/user"), auth=_auth(service), verify=False, timeout=10)
    assert me.status_code == 200, me.text
    anonymous = requests.get(_api(service, "/version"), verify=False, timeout=10)
    assert anonymous.status_code == 403
    assert me.json()["login"] == service.admin_user
    assert me.json()["is_admin"] is True

    # Installer is locked and anonymous browsing requires sign-in.
    install = requests.get(service.service_urls["Web UI"] + "/install", verify=False, timeout=10, allow_redirects=False)
    assert install.status_code != 200
    explore = requests.get(service.service_urls["Web UI"] + "/explore/repos", verify=False, timeout=10, allow_redirects=False)
    assert explore.status_code in (302, 303, 401, 403)

    with bundle.server.get_server_connection() as conn:
        assert service.check(conn)["status"] == "running"
        assert service.get_health(conn)["healthy"] is True


def test_admin_survives_restart(forgejo):
    bundle, _, service = forgejo
    with bundle.server.get_server_connection() as conn:
        service.spin_down(conn)
        service.spin_up(conn)  # admin creation must be idempotent
    _wait_for_https(service, bundle)
    me = requests.get(_api(service, "/user"), auth=_auth(service), verify=False, timeout=10)
    assert me.status_code == 200, me.text


def test_github_repo_service_clones_private_forgejo_repo_over_ssh(forgejo):
    bundle, infra, service = forgejo
    repo = f"mlox-it-{uuid.uuid4().hex[:8]}"
    created = requests.post(
        _api(service, "/user/repos"),
        auth=_auth(service),
        json={"name": repo, "private": True, "auto_init": True, "readme": "Default"},
        verify=False,
        timeout=30,
    )
    assert created.status_code == 201, created.text

    host = bundle.server.ip
    link = f"ssh://git@{host}:{service.ssh_port}/{service.admin_user}/{repo}.git"
    repo_config = load_config(get_stacks_path(), "/github", "mlox.github.yaml")
    assert repo_config is not None
    added = add_service(infra, host, repo_config, {"${GITHUB_LINK}": link, "${GITHUB_PRIVATE}": True})
    assert added is not None
    repo_service = added.services[-1]
    try:
        with bundle.server.get_server_connection() as conn:
            repo_service.setup(conn)  # generates the deploy key
        assert repo_service.deploy_key

        key = requests.post(
            _api(service, f"/repos/{service.admin_user}/{repo}/keys"),
            auth=_auth(service),
            json={"title": "mlox-integration", "key": repo_service.deploy_key, "read_only": True},
            verify=False,
            timeout=30,
        )
        assert key.status_code == 201, key.text

        with bundle.server.get_server_connection() as conn:
            repo_service.git_clone(conn)
            status = repo_service.check(conn)
            repo_service.git_pull(conn)
        assert repo_service.cloned is True
        assert status["exists"] is True
        assert "README.md" in status["files"]
        assert repo_service.get_url() == f"https://{host}/{service.admin_user}/{repo}"
    finally:
        if infra.get_service(repo_service.name):
            remove_service(infra, repo_service.name)
