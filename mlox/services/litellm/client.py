"""Client for managing models on a running LiteLLM gateway's Admin API."""

from __future__ import annotations

import base64
import json
import ssl
from dataclasses import dataclass
from typing import Any, Dict, List
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


@dataclass
class LiteLLMClient:
    """Talk to a running LiteLLM gateway's model-management endpoints (`/model/*`)."""

    address: str
    api_key: str
    verify_tls: bool = False
    timeout: float = 10.0

    def __post_init__(self) -> None:
        self.address = self.address.rstrip("/")

    def _request(
        self, method: str, path: str, *, data: Dict[str, Any] | None = None
    ) -> Dict[str, Any]:
        url = f"{self.address}{path}"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        payload = None
        if data is not None:
            payload = json.dumps(data).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(url=url, method=method, headers=headers, data=payload)
        context = None
        if url.startswith("https://"):
            context = (
                ssl.create_default_context()
                if self.verify_tls
                else ssl._create_unverified_context()
            )
        try:
            with urlopen(request, timeout=self.timeout, context=context) as response:
                body = response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LiteLLM API error {exc.code} on {path}: {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Could not reach LiteLLM at {url}: {exc.reason}") from exc
        if not body:
            return {}
        return json.loads(body)

    def list_models(self) -> List[Dict[str, Any]]:
        """Return the gateway's current model list (provider keys masked by LiteLLM)."""
        response = self._request("GET", "/model/info")
        return list(response.get("data", []) or [])

    def add_model(self, model_name: str, litellm_params: Dict[str, Any]) -> Dict[str, Any]:
        """Register a new model entry via ``POST /model/new``."""
        return self._request(
            "POST",
            "/model/new",
            data={"model_name": model_name, "litellm_params": litellm_params},
        )

    def delete_model(self, model_id: str) -> Dict[str, Any]:
        """Remove a model entry by its db id via ``POST /model/delete``."""
        return self._request("POST", "/model/delete", data={"id": model_id})


def build_ollama_litellm_params(
    host: str, port: str | int = "", user: str = "", pw: str = ""
) -> Dict[str, Any]:
    """``litellm_params`` for an ``ollama/<model>`` entry served by a Traefik-fronted Ollama.

    Mirrors ``LiteLLMDockerService.write_litellm_config``: HTTPS against a
    self-signed certificate (``ssl_verify=False``) with Basic auth carried in
    ``extra_headers``, since LiteLLM's ollama provider has no native Basic-auth
    support.
    """
    port_str = f":{port}" if port else ""
    params: Dict[str, Any] = {"api_base": f"https://{host}{port_str}", "ssl_verify": False}
    if user:
        token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("utf-8")
        params["extra_headers"] = {"Authorization": f"Basic {token}"}
    return params
