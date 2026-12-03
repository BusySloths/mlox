import logging

import json  # For parsing docker command JSON output
from dataclasses import dataclass
from typing import Any, ClassVar, Dict

from mlox.executors import TaskGroup
from mlox.firewall import FirewallPolicy
from mlox.server import AbstractDockerServer, AbstractHealthServer, ServerCapability
from mlox.servers.ubuntu.native import UbuntuNativeServer
from mlox.contracts.servers import AbstractBackendUpdatableServer

# Configure logging (optional, but recommended)
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@dataclass
class UbuntuDockerServer(
    UbuntuNativeServer, AbstractHealthServer, AbstractDockerServer, AbstractBackendUpdatableServer
):
    capabilities: ClassVar[set[ServerCapability]] = {
        ServerCapability.SYSTEM_UPDATABLE,
        ServerCapability.BACKEND_UPDATABLE,
        ServerCapability.HEALTH,
        ServerCapability.LOGS,
        ServerCapability.GIT,
        ServerCapability.FIREWALL,
        ServerCapability.TUNNEL,
        ServerCapability.INITIAL_AUTH_PASSWORD,
        ServerCapability.TERMINAL,
        ServerCapability.DOCKER,
    }

    def update_backend_packages(self) -> frozenset[str]:
        from .updates import DOCKER_PACKAGES
        return DOCKER_PACKAGES

    def update_fixes(self):
        from mlox.contracts.servers.updates import UpdateFix
        return [UpdateFix("docker-api-compatibility", "Preserve Docker API 1.24 compatibility; restarts Docker.",
                          "before", "_prepare_docker_update", tuple(sorted(self.update_backend_packages()))),
                UpdateFix("docker-api-verify", "Verify Docker is active after updating.",
                          "after", "_verify_docker_update", tuple(sorted(self.update_backend_packages())))]

    def _prepare_docker_update(self, conn) -> None:
        from .updates import run_required
        # A dedicated drop-in preserves unrelated administrator overrides.
        run_required(conn, "mkdir -p /etc/systemd/system/docker.service.d")
        run_required(conn, "printf '%s\\n' '[Service]' 'Environment=DOCKER_MIN_API_VERSION=1.24' "
                     "> /etc/systemd/system/docker.service.d/mlox-api-compatibility.conf")
        run_required(conn, "systemctl daemon-reload")
        run_required(conn, "systemctl restart docker")

    def _verify_docker_update(self, conn) -> None:
        from .updates import run_required
        run_required(conn, "systemctl is-active --quiet docker")

    def __post_init__(self):
        super().__post_init__()
        self.backend = ["docker"]

    def firewall_apply_policy(self, policy: FirewallPolicy) -> None:
        self.firewall_validate_policy(policy)
        with self.get_server_connection() as conn:
            self.exec.firewall_apply_policy(conn, policy, int(self.port), docker=True)

    def _firewall_grant_profile(self) -> tuple[bool, bool]:
        return True, False

    def firewall_persist_policy(self, policy: FirewallPolicy) -> None:
        self.firewall_validate_policy(policy)
        with self.get_server_connection() as conn:
            self.exec.firewall_persist_policy(conn, policy, int(self.port), docker=True)

    def setup_backend(self) -> None:
        self.state = "starting"
        with self.get_server_connection() as conn:  # MyPy will understand this call
            # Ensure apt is ready (avoid dpkg lock races on fresh instances)
            self._apt_wait(conn)
            self.exec.execute(
                conn,
                "DEBIAN_FRONTEND=noninteractive apt-get -yq -o DPkg::Lock::Timeout=300 install ca-certificates curl",
                group=TaskGroup.SYSTEM_PACKAGES,
                sudo=True,
            )
            self.exec.execute(
                conn,
                "install -m 0755 -d /etc/apt/keyrings",
                group=TaskGroup.FILESYSTEM,
                sudo=True,
            )
            self.exec.execute(
                conn,
                "curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc",
                group=TaskGroup.NETWORKING,
                sudo=True,
            )
            self.exec.execute(
                conn,
                "chmod a+r /etc/apt/keyrings/docker.asc",
                group=TaskGroup.FILESYSTEM,
                sudo=True,
            )

            # Use double quotes inside the single-quoted sh -c command string
            repo_line = 'deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable'
            full_cmd = (
                f"sh -c 'echo \"{repo_line}\" > /etc/apt/sources.list.d/docker.list'"
            )
            self.exec.execute(
                conn,
                full_cmd,
                group=TaskGroup.FILESYSTEM,
                sudo=True,
                pty=False,
            )  # pty=False should be fine
            self._apt_wait(conn)
            self.exec.execute(
                conn,
                "DEBIAN_FRONTEND=noninteractive apt-get -yq -o DPkg::Lock::Timeout=300 update",
                group=TaskGroup.SYSTEM_PACKAGES,
                sudo=True,
            )
            self.exec.execute(
                conn,
                "DEBIAN_FRONTEND=noninteractive apt-get -yq -o DPkg::Lock::Timeout=300 install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin",
                group=TaskGroup.SYSTEM_PACKAGES,
                sudo=True,
            )
            # print("Done installing docker")
            self.exec.execute(
                conn,
                "docker --version",
                group=TaskGroup.CONTAINER_RUNTIME,
                sudo=True,
            )
            self._apply_docker_29_patch(conn)
            self.state = "running"

    def _apply_docker_29_patch(self, conn) -> None:
        """Applies a patch to Docker to set the minimum API version to 1.24 (Docker 20.10 / 29)
        - systemctl edit docker.service
        - Add this part above the line ### Lines below this comment will be discarded:
        `[Service]
        Environment=DOCKER_MIN_API_VERSION=1.24`
        - Save the file and exit
        - systemctl restart docker
        """
        logger.info("Applying Docker 20.10 (API v1.24) compatibility patch...")
        override_dir = "/etc/systemd/system/docker.service.d"
        override_file = f"{override_dir}/override.conf"
        create_dir_cmd = f"mkdir -p {override_dir}"
        write_override_cmd = (
            "sh -c "
            f"\"printf '%s\\\\n' '[Service]' 'Environment=DOCKER_MIN_API_VERSION=1.24' > {override_file}\""
        )
        self.exec.execute(
            conn,
            create_dir_cmd,
            group=TaskGroup.FILESYSTEM,
            sudo=True,
            pty=False,
        )
        self.exec.execute(
            conn,
            write_override_cmd,
            group=TaskGroup.CONTAINER_RUNTIME,
            sudo=True,
            pty=False,
        )
        self.exec.execute(
            conn,
            "systemctl daemon-reload",
            group=TaskGroup.SERVICE_CONTROL,
            sudo=True,
            pty=False,
        )
        self.exec.execute(
            conn,
            "systemctl restart docker",
            group=TaskGroup.SERVICE_CONTROL,
            sudo=True,
            pty=False,
        )
        logger.info("Docker compatibility patch applied.")

    def teardown_backend(self) -> None:
        """Uninstalls Docker Engine and related packages."""
        self.state = "shutdown"
        with self.get_server_connection() as conn:
            logger.info("Stopping and disabling Docker service...")
            self.exec.execute(
                conn,
                "systemctl stop docker",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
                pty=True,
            )
            self.exec.execute(
                conn,
                "systemctl disable docker",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
                pty=True,
            )
            logger.info("Purging Docker packages...")
            self.exec.execute(
                conn,
                "apt-get purge -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker-ce-rootless-extras",
                group=TaskGroup.SYSTEM_PACKAGES,
                sudo=True,
            )
            logger.info("Removing Docker directories...")
            self.exec.execute(
                conn,
                "rm -rf /var/lib/docker",
                group=TaskGroup.FILESYSTEM,
                sudo=True,
            )
            self.exec.execute(
                conn,
                "rm -rf /var/lib/containerd",
                group=TaskGroup.FILESYSTEM,
                sudo=True,
            )  # Also remove containerd data
            # /etc/docker should be removed by purge, but an extra check doesn't hurt if needed.
            # self.exec.exec_command(conn, "rm -rf /etc/docker", sudo=True)
            logger.info("Docker uninstalled.")
            self.state = "no-backend"

    def get_backend_status(self) -> Dict[str, Any]:
        status_info: Dict[str, Any] = {}
        with self.get_server_connection() as conn:
            # Check Docker status
            # systemctl is-active returns 0 for active, non-zero otherwise
            # pty=False is generally better for non-interactive status checks
            active_result = self.exec.execute(
                conn,
                "systemctl is-active docker",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
                pty=False,
            )
            status_info["backend.is_running"] = active_result == "active"
            status_info["docker.is_running"] = active_result == "active"

            enabled_result = self.exec.execute(
                conn,
                "systemctl is-enabled docker",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
                pty=False,
            )
            status_info["docker.is_enabled"] = enabled_result == "enabled"

            if status_info["docker.is_running"]:
                # Get Docker version
                try:
                    version_json_str = self.exec.execute(
                        conn,
                        "docker version --format '{{json .}}'",
                        group=TaskGroup.CONTAINER_RUNTIME,
                        sudo=True,
                        pty=False,
                    )
                    if version_json_str:
                        status_info["docker.version"] = json.loads(version_json_str)
                    else:
                        status_info["docker.version"] = "Error retrieving version"
                except json.JSONDecodeError as e:
                    logger.error(f"Failed to parse Docker version JSON: {e}")
                    status_info["docker.version"] = "Error parsing version JSON"
                except Exception as e:
                    logger.error(f"Error getting Docker version: {e}")
                    status_info["docker.version"] = "Error retrieving version"

                # Get list of all containers (running and stopped)
                try:
                    containers_json_str = self.exec.execute(
                        conn,
                        "docker ps -a --format '{{json .}}'",
                        group=TaskGroup.CONTAINER_RUNTIME,
                        sudo=True,
                        pty=False,
                    )
                    if containers_json_str:
                        # Each line is a JSON object, so we need to parse them individually
                        containers_list = []
                        for line in containers_json_str.strip().split("\n"):
                            if line:  # Ensure line is not empty
                                containers_list.append(json.loads(line))
                        status_info["docker.containers"] = containers_list
                    else:
                        status_info["docker.containers"] = []  # No containers or error
                except json.JSONDecodeError as e:
                    logger.error(f"Failed to parse Docker containers JSON: {e}")
                    status_info["docker.containers"] = "Error parsing containers JSON"
                except Exception as e:
                    logger.error(f"Error getting Docker containers: {e}")
                    status_info["docker.containers"] = "Error retrieving containers"
        return status_info

    def start_backend_runtime(self) -> None:
        with self.get_server_connection() as conn:
            self.exec.execute(
                conn,
                "systemctl start docker",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
            )

    def stop_backend_runtime(self) -> None:
        with self.get_server_connection() as conn:
            self.exec.execute(
                conn,
                "systemctl stop docker",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
            )
