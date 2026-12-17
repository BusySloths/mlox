"""Docker deployment adapter for LiteLLM gateway services.

Purpose:
- Materialize LiteLLM configuration, start containerized gateway components, and publish endpoints.

Key public classes/functions:
- ``LiteLLMDockerService``

Expected runtime mode:
- Remote executor (invoked from CLI/UI/TUI orchestration)

Related modules (plain-text links):
- mlox.service
- mlox.services.litellm.ui
"""

import logging
import json

from dataclasses import dataclass, field
from typing import Dict, Any, List, cast

import yaml

from mlox.service import (
    AbstractLogService,
    AbstractModelServerService,
    AbstractModelRegistryService,
    AbstractService,
    AbstractAppService,
    ServiceCapability,
)
from mlox.services.litellm.client import LiteLLMClient


# Configure logging (optional, but recommended)
logging.basicConfig(
    level=logging.INFO,
    format="[%(levelname)s] %(asctime)s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


@dataclass
class LiteLLMDockerService(
    AbstractService, AbstractModelServerService, AbstractModelRegistryService, AbstractAppService, AbstractLogService
):
    capabilities = {
        ServiceCapability.LLM,
        ServiceCapability.MODEL_SERVER,
        ServiceCapability.MODEL_REGISTRY,
        ServiceCapability.APP,
        ServiceCapability.LOGS,
    }
    web_ui_url_label = "Login"
    web_ui_login_fields = ("username", "password")
    litellm_config: str
    ui_user: str
    ui_pw: str
    ui_port: str | int
    service_port: str | int
    slack_webhook: str
    api_key: str
    ollama_script: str = ""
    compose_service_names: Dict[str, str] = field(
        init=False,
        default_factory=lambda: {
            "LiteLLM": "litellm",
            "LiteLLM Database": "postgres",
            "LiteLLM Redis": "redis",
        },
    )

    def setup(self, conn) -> None:
        # copy files to target
        self.exec.fs_create_dir(conn, self.target_path)
        template = self.resolve_asset(self.template)
        self.exec.fs_copy(
            conn, str(template), f"{self.target_path}/{self.target_docker_script}"
        )
        if self.ollama_script:
            ollama_script = self.resolve_asset(self.ollama_script)
            self.exec.fs_copy(
                conn, str(ollama_script), f"{self.target_path}/entrypoint.sh"
            )
        self.write_litellm_config(conn)
        self.exec.tls_setup(conn, conn.host, self.target_path)

        env_path = f"{self.target_path}/{self.target_docker_env}"
        self.exec.fs_create_empty_file(conn, env_path)
        self.exec.fs_append_line(
            conn, env_path, f"MY_LITELLM_MASTER_KEY={self.api_key}"
        )
        self.exec.fs_append_line(
            conn, env_path, f"MY_LITELLM_SLACK_WEBHOOK={self.slack_webhook}"
        )
        self.exec.fs_append_line(conn, env_path, f"MY_LITELLM_PORT={self.ui_port}")
        self.exec.fs_append_line(
            conn, env_path, f"MY_LITELLM_SERVICE_PORT={self.service_port}"
        )
        self.exec.fs_append_line(conn, env_path, f"MY_LITELLM_USERNAME={self.ui_user}")
        self.exec.fs_append_line(conn, env_path, f"MY_LITELLM_PASSWORD={self.ui_pw}")
        self.exec.fs_append_line(conn, env_path, f"MY_LITELLM_PUBLIC_HOST={conn.host}")
        self.exec.fs_append_line(conn, env_path, f"MY_LITELLM_NAME={self.name}")

        self.compose_service_names = {
            "LiteLLM": f"{self.name}-litellm",
            "LiteLLM Database": f"{self.name}-postgres",
            "LiteLLM Redis": f"{self.name}-redis",
        }

        self.service_urls["Login"] = (
            f"https://{conn.host}:{self.ui_port}/fallback/login"
        )
        # The compose file exposes a single host port (ui_port) mapped to the
        # container's internal port 4000, which serves both the UI and the
        # model API - service_port is that internal container port, not a
        # second host-reachable port. Using it here made "Service" point at
        # an address nothing was listening on from outside the container.
        self.service_urls["Service"] = f"https://{conn.host}:{self.ui_port}"
        self.service_ports["Service"] = int(self.ui_port)
        self.state = "running"

    def teardown(self, conn):
        self.exec.docker_down(
            conn,
            f"{self.target_path}/{self.target_docker_script}",
            f"{self.target_path}/{self.target_docker_env}",
            remove_volumes=True,
        )
        self.exec.fs_delete_dir(conn, self.target_path)
        self.state = "un-initialized"

    def spin_up(self, conn) -> bool:
        return self.compose_up(conn)

    def spin_down(self, conn) -> bool:
        return self.compose_down(conn)

    def check(self, conn) -> Dict:
        services: Dict[str, str] = {}
        try:
            for label, service in self.compose_service_names.items():
                docker_state = self.exec.docker_service_state(conn, service)
                services[label] = docker_state or "unknown"
        except Exception as exc:
            logging.error("Error retrieving LiteLLM service state: %s", exc)
            self.state = "unknown"
            return {"status": "unknown", "services": services}

        if services and all(state == "running" for state in services.values()):
            status = "running"
        elif any(state in {"created", "restarting"} for state in services.values()):
            status = "starting"
        elif services and all(state == "exited" for state in services.values()):
            status = "stopped"
        else:
            status = "unknown"

        if status == "running":
            self.state = "running"
        elif status == "stopped":
            self.state = "stopped"
        elif status == "starting":
            self.state = "running"
        else:
            self.state = "unknown"

        return {"status": status, "services": services}

    def is_model(self, name: str) -> bool:
        return any(entry.get("name") == name for entry in self.list_supported_models())

    def get_registry(self) -> AbstractModelRegistryService:
        """The gateway owns the registry of routes served by this endpoint."""
        return cast(AbstractModelRegistryService, self)

    def list_supported_models(self) -> List[Dict[str, Any]]:
        return self.list_models()

    def list_models(self, filter: str | None = None) -> List[Dict[str, Any]]:
        """Query the running gateway's own model list (nothing is cached locally).

        Models are no longer seeded at mlox creation time - they are added
        and removed through LiteLLM's own Admin API, see
        ``mlox.services.litellm.client`` and the TUI's LiteLLM settings tab.
        """
        try:
            models = self._client().list_models()
        except Exception:
            return []
        return [
            {
                "name": str(entry.get("model_name", "-")),
                "version": "-",
                "type": "LiteLLM",
                "status": self.state,
                "model_uri": str((entry.get("litellm_params", {}) or {}).get("model", "-")),
            }
            for entry in models
            if not filter or filter in str(entry.get("model_name", "-"))
        ]

    def _client(self) -> LiteLLMClient:
        return LiteLLMClient(
            address=self.service_urls.get("Service", ""), api_key=self.api_key
        )

    def get_example(
        self,
        model: Dict[str, Any] | None = None,
        input_example: Any | None = None,
    ) -> str:
        model_name = str((model or {}).get("name") or "tinyllama")
        payload = {
            "model": model_name,
            "messages": [{"role": "user", "content": "Hello"}],
        }
        return "\n".join(
            [
                f"curl -k -H 'Authorization: Bearer {self.api_key}' \\",
                f"  {self.service_urls.get('Service', '').rstrip('/')}/chat/completions \\",
                "  -H 'Content-Type: application/json' \\",
                f"  -d '{json.dumps(payload)}'",
            ]
        )

    def get_secrets(self) -> Dict[str, Dict]:
        secrets: Dict[str, Dict] = {}

        if self.api_key:
            secrets["litellm_api_access"] = {"api_key": self.api_key}

        if self.slack_webhook:
            secrets["litellm_slack_alerting"] = {"webhook_url": self.slack_webhook}

        credentials = {
            key: value
            for key, value in {
                "username": self.ui_user,
                "password": self.ui_pw,
            }.items()
            if value
        }
        if credentials:
            secrets["litellm_ui_credentials"] = credentials

        return secrets

    def write_litellm_config(self, conn) -> None:
        """Generate a bare LiteLLM config: no models are seeded at creation time.

        Models (Ollama-served or otherwise) are added and removed afterwards
        through LiteLLM's own Admin API (``/model/new``, ``/model/delete``),
        which persists to the Postgres database this stack already
        provisions - see ``mlox.services.litellm.client`` and the TUI's
        LiteLLM settings tab. mlox's job here is standing up the gateway,
        not duplicating the model-management surface LiteLLM already owns.
        """
        config_path = f"{self.target_path}/litellm-config.yaml"

        config: Dict[str, Any] = {
            "model_list": [],
            "router_settings": {
                "redis_host": "redis",
                "redis_password": "SDsdgFsfm4lmf43lfnm34lkf",
                "redis_port": 6379,
            },
        }

        config_content = yaml.safe_dump(config, sort_keys=False)
        self.exec.fs_write_file(conn, config_path, config_content)
