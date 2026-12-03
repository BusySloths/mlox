import re
import logging
import shlex

from dataclasses import dataclass, field
from typing import Any, ClassVar, Dict

from mlox.executors import TaskGroup
from mlox.firewall import FirewallPolicyRule, FirewallStatus
from mlox.server import AbstractKubernetesServer, ServerCapability
from mlox.servers.ubuntu.docker import UbuntuDockerServer
from mlox.servers.ubuntu.k3s_firewall import k3s_ingress_extension
from mlox.servers.ubuntu.native import UbuntuNativeServer

# Configure logging (optional, but recommended)
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

K3S_INSTALLER_PATH = "/tmp/mlox-install-k3s.sh"


@dataclass
class UbuntuK3sServer(
    UbuntuDockerServer,
    AbstractKubernetesServer,
):
    capabilities: ClassVar[set[ServerCapability]] = {
        ServerCapability.SYSTEM_UPDATABLE,
        ServerCapability.HEALTH,
        ServerCapability.LOGS,
        ServerCapability.GIT,
        ServerCapability.FIREWALL,
        ServerCapability.TUNNEL,
        ServerCapability.INITIAL_AUTH_PASSWORD,
        ServerCapability.TERMINAL,
        ServerCapability.KUBERNETES,
    }

    controller_url: str = field(
        default="", metadata={"help": "Optional URL of the k3s controller node"}
    )
    controller_token: str = field(
        default="", metadata={"help": "Optional token for the k3s controller node"}
    )
    controller_uuid: str = field(
        default="", metadata={"help": "Optional UUID of the k3s controller node"}
    )
    kubeconfig_path: str = field(
        default="/etc/rancher/k3s/k3s.yaml",
        metadata={"help": "Path to the kubeconfig file for k3s"},
        init=False,
    )

    def update_backend_packages(self) -> frozenset[str]:
        # K3s and its bundled containerd are installed outside APT.
        return frozenset()

    def update_fixes(self):
        return []

    def update_backend_note(self) -> str:
        return ("K3s runtime updates require a coordinated cluster upgrade and are not supported here. "
                "System APT updates remain available.")

    def __post_init__(self):
        super().__post_init__()
        if len(self.controller_url) > 6 and len(self.controller_token) > 6:
            self.backend = ["kubernetes-agent", "k3s-agent"]
        else:
            self.backend = ["kubernetes", "k3s"]

    def firewall_apply_policy(self, policy) -> None:
        self.firewall_validate_policy(policy)
        with self.get_server_connection() as conn:
            self.exec.firewall_apply_policy(conn, policy, int(self.port), docker=False, ingress=k3s_ingress_extension(policy))

    def _firewall_grant_profile(self) -> tuple[bool, bool]:
        return False, True

    def firewall_persist_policy(self, policy) -> None:
        self.firewall_validate_policy(policy)
        with self.get_server_connection() as conn:
            self.exec.firewall_persist_policy(conn, policy, int(self.port), docker=False, ingress=k3s_ingress_extension(policy))

    def firewall_policy_rules(self) -> tuple[FirewallPolicyRule, ...]:
        return (
            FirewallPolicyRule("Existing connections", "Already tracked: established / related", "Allow"),
            FirewallPolicyRule("K3s networking", "Trust every cluster node address before applying", "Trusted sources"),
            FirewallPolicyRule("Cluster interfaces", "Default CNI bridge and Flannel VXLAN", "Host access"),
            FirewallPolicyRule("NodePort ingress", "Original destination port before forwarding", "Public + trusted"),
            FirewallPolicyRule("IPv6 control", "ICMPv6", "Allow"),
            FirewallPolicyRule("Other inbound", "All other traffic", "Block"),
        )

    def firewall_status(self) -> FirewallStatus:
        from dataclasses import replace

        status = UbuntuNativeServer.firewall_status(self)
        if status.active is not True:
            return status
        with self.get_server_connection() as conn:
            check = (
                "iptables -t mangle -C PREROUTING -j MLOX-INGRESS && "
                "ip6tables -t mangle -C PREROUTING -j MLOX-INGRESS && "
                "echo MLOX_INGRESS_ACTIVE"
            )
            output = self.exec.execute(
                conn,
                f"sh -c {shlex.quote(check)}",
                group=TaskGroup.NETWORKING, sudo=True,
            )
        if output is None or "MLOX_INGRESS_ACTIVE" not in output:
            return replace(status, error="K3s ingress policy is missing in at least one address family.")
        return status

    def setup_backend(self):
        self.state = "starting"

        is_agent = len(self.controller_url) > 6 and len(self.controller_token) > 6
        agent_str = self._k3s_agent_install_env()

        with self.get_server_connection() as conn:
            self._execute_required(
                conn,
                f"curl -sfL https://get.k3s.io -o {K3S_INSTALLER_PATH}",
                group=TaskGroup.NETWORKING,
                sudo=False,
            )
            self.exec.fs_set_permissions(conn, K3S_INSTALLER_PATH, "700")
            self._execute_required(
                conn,
                f"{agent_str}sh {K3S_INSTALLER_PATH}",
                group=TaskGroup.SYSTEM_PACKAGES,
                sudo=True,
            )
            self._execute_required(
                conn,
                f"systemctl status {'k3s-agent' if is_agent else 'k3s'}",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
            )
            if is_agent:
                self.state = "running"
                return

            self._execute_required(
                conn, "kubectl get nodes", group=TaskGroup.KUBERNETES, sudo=True
            )
            self._execute_required(
                conn, "kubectl version", group=TaskGroup.KUBERNETES, sudo=True
            )

            # Install Helm CLI
            logger.info("Installing Helm CLI...")
            self._execute_required(
                conn,
                "curl -fsSL -o get_helm.sh https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3",
                group=TaskGroup.NETWORKING,
                sudo=False,
            )
            self.exec.fs_set_permissions(conn, "get_helm.sh", "700")
            # The get_helm.sh script typically installs to /usr/local/bin/helm, which might require sudo.
            self._execute_required(
                conn,
                "./get_helm.sh",
                group=TaskGroup.SYSTEM_PACKAGES,
                sudo=True,
            )
            self._execute_required(
                conn,
                "helm version",
                group=TaskGroup.KUBERNETES,
                sudo=True,
            )  # Verify helm installation, using sudo to match kubectl checks
            logger.info("Helm CLI installed successfully.")
            self.state = "running"

    def _execute_required(self, conn, command: str, **kwargs) -> str:
        output = self.exec.execute(conn, command, **kwargs)
        if output is None:
            raise RuntimeError(f"Required k3s setup command failed: {command}")
        return str(output)

    def _k3s_agent_install_env(self) -> str:
        if len(self.controller_url) <= 6 or len(self.controller_token) <= 6:
            return ""
        controller_url = shlex.quote(self.controller_url.strip())
        controller_token = shlex.quote(self.controller_token.strip())
        return f"K3S_URL={controller_url} K3S_TOKEN={controller_token} "

    def teardown_backend(self) -> None:
        self.state = "shutdown"
        """Uninstalls k3s using the official uninstall scripts."""
        uninstalled = False
        with self.get_server_connection() as conn:
            # Try server uninstall script first
            logger.info("Attempting to uninstall k3s server...")
            try:
                # Check if server uninstall script exists
                if conn.run("test -f /usr/local/bin/k3s-uninstall.sh", warn=True).ok:
                    self.exec.execute(
                        conn,
                        "/usr/local/bin/k3s-uninstall.sh",
                        group=TaskGroup.SYSTEM_PACKAGES,
                        sudo=True,
                        pty=True,
                    )
                    logger.info("k3s server uninstalled successfully.")
                    uninstalled = True
                else:
                    logger.info("/usr/local/bin/k3s-uninstall.sh not found.")
            except Exception as e:
                logger.warning(
                    f"Failed to run k3s-uninstall.sh or script not present: {e}"
                )

            if not uninstalled:
                # Try agent uninstall script if server uninstall didn't run or wasn't applicable
                logger.info("Attempting to uninstall k3s agent...")
                try:
                    if conn.run(
                        "test -f /usr/local/bin/k3s-agent-uninstall.sh", warn=True
                    ).ok:
                        self.exec.execute(
                            conn,
                            "/usr/local/bin/k3s-agent-uninstall.sh",
                            group=TaskGroup.SYSTEM_PACKAGES,
                            sudo=True,
                            pty=True,
                        )
                        logger.info("k3s agent uninstalled successfully.")
                        uninstalled = True
                    else:
                        logger.info("/usr/local/bin/k3s-agent-uninstall.sh not found.")
                except Exception as e:
                    logger.warning(
                        f"Failed to run k3s-agent-uninstall.sh or script not present: {e}"
                    )

            if not uninstalled:
                logger.warning(
                    "Neither k3s server nor agent uninstall scripts were found or ran successfully. k3s might still be present."
                )
            self.state = "no-backend"

    def get_backend_status(self) -> Dict[str, Any]:
        backend_info: Dict[str, Any] = {}
        with self.get_server_connection() as conn:
            # Check k3s status
            k3s_status = self.exec.execute(
                conn,
                "systemctl is-active k3s || true",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
                pty=False,
            )
            backend_info["k3s.is_running"] = str(k3s_status).strip() == "active"

            # Check k3s-agent status
            agent_status = self.exec.execute(
                conn,
                "systemctl is-active k3s-agent || true",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
                pty=False,
            )
            backend_info["k3s-agent.is_running"] = str(agent_status).strip() == "active"
            backend_info["backend.is_running"] = bool(
                backend_info["k3s.is_running"] or backend_info["k3s-agent.is_running"]
            )

            if not backend_info["k3s.is_running"]:
                return backend_info

            # If k3s is running, get controller token and node status.
            try:
                token_output = self.exec.execute(
                    conn,
                    "cat /var/lib/rancher/k3s/server/node-token",
                    group=TaskGroup.FILESYSTEM,
                    sudo=True,
                    pty=True,
                )
                if token_output:
                    if "password: " in token_output:
                        token = token_output.split("password: ", 1)[1].strip()
                    else:
                        token = token_output.strip()
                    if token:
                        backend_info["k3s.token"] = token
            except Exception as e:
                logger.warning(f"Could not get k3s token: {e}")

            try:
                node_output = self.exec.execute(
                    conn,
                    "kubectl get nodes -o wide",
                    group=TaskGroup.KUBERNETES,
                    sudo=True,
                    pty=False,
                )
                # Parse kubectl get nodes output (simple parsing assuming standard format)
                nodes = []
                lines = node_output.strip().split("\n") if node_output else []
                if len(lines) > 1:  # Skip header line
                    header_parts = lines[0].split()
                    for line in lines[1:]:
                        parts = re.split(r"\s{2,}", line)
                        if len(parts) >= 2:
                            res = {
                                header_parts[i]: parts[i]
                                for i in range(min(len(header_parts), len(parts)))
                            }
                            nodes.append(res)
                backend_info["k3s.nodes"] = nodes
            except Exception as e:
                logger.warning(f"Could not get k3s node info: {e}")
                backend_info["k3s.nodes"] = "Error retrieving node info"
        return backend_info

    def start_backend_runtime(self) -> None:
        with self.get_server_connection() as conn:
            self.exec.execute(
                conn,
                "systemctl start k3s",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
            )

    def stop_backend_runtime(self) -> None:
        with self.get_server_connection() as conn:
            self.exec.execute(
                conn,
                "systemctl stop k3s",
                group=TaskGroup.SERVICE_CONTROL,
                sudo=True,
            )
