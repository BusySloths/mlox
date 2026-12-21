from __future__ import annotations

import importlib

from mlox.ui.registry import register

_REGISTERED = False

_TUI_SERVICE_BINDINGS: dict[str, dict[str, tuple[str, ...]]] = {
    "mlox.tui.services.jitsi": {
        "config_ids": ("jitsi-stable-10741-docker",),
        "function_names": ("settings",),
    },
    "mlox.tui.services.minio": {
        "config_ids": ("minio-release-2025-07-23-docker",),
        "function_names": ("settings",),
    },
    "mlox.tui.services.docker_proxy": {
        "config_ids": ("docker-proxy-1-docker", "docker-proxy-1.0.0-docker"),
        "function_names": ("settings",),
    },
    "mlox.tui.services.otel": {
        "config_ids": ("otel-0.146.1-docker",),
        "function_names": ("settings",),
    },
    "mlox.tui.services.openbao": {
        "config_ids": ("openbao-docker",),
        "function_names": ("settings",),
    },
    "mlox.tui.services.postgres": {
        "config_ids": ("postgres-16-bullseye-docker",),
        "function_names": ("settings",),
    },
    "mlox.tui.services.influx": {
        "config_ids": ("influx-3.12.0-core-docker",),
        "function_names": ("settings",),
    },
    "mlox.tui.services.mlflow_gateway": {
        "config_ids": (
            "mlflow-gateway-3.8.1-docker",
            "mlflow-gateway-3.8.1-k3s",
            "mlflow-gateway-3.8.1-k3s-managed-tls",
        ),
        "function_names": ("settings",),
    },
    "mlox.tui.services.litellm": {
        "config_ids": ("litellm-1.113.5-docker",),
        "function_names": ("settings",),
    },
}


def register_builtin_tui_services() -> None:
    global _REGISTERED
    if _REGISTERED:
        return

    _REGISTERED = True
    for module_path, binding in _TUI_SERVICE_BINDINGS.items():
        module = importlib.import_module(module_path)
        for function_name in binding["function_names"]:
            handler = getattr(module, function_name, None)
            if handler is None:
                continue
            for config_id in binding["config_ids"]:
                register(
                    config_id=config_id,
                    frontend="tui",
                    function_name=function_name,
                    handler=handler,
                )

    setup_module = importlib.import_module("mlox.tui.services.setup")
    for config_id, handler in setup_module.SETUP_HANDLERS.items():
        register(
            config_id=config_id,
            frontend="tui",
            function_name="setup",
            handler=handler,
        )
