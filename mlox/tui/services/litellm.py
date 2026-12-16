"""LiteLLM model list, with Ollama model add/remove via its own Admin API."""
from __future__ import annotations

from typing import Any

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, DataTable, Select, Static

from mlox.application.use_cases.litellm import (
    add_ollama_model,
    list_models,
    list_models_for_ollama_service,
    list_ollama_services,
    remove_model,
)


class LiteLLMSettingsPanel(VerticalScroll):
    def __init__(self, infra: Any, bundle: Any, service: Any) -> None:
        super().__init__()
        self.infra, self.bundle, self.service = infra, bundle, service
        self.models: list[dict[str, Any]] = []

    def compose(self) -> ComposeResult:
        yield Static("LiteLLM Models", classes="litellm-title")
        table = DataTable(id="litellm-models")
        table.cursor_type = "row"
        table.add_columns("Model name", "Provider model", "API base", "Model ID")
        yield table
        with Horizontal(classes="litellm-actions"):
            yield Button("Refresh", id="litellm-refresh", variant="primary")
            yield Button("Remove selected", id="litellm-remove", variant="warning")

        with Vertical(classes="litellm-add"):
            yield Static(
                "Add a model served by an existing Ollama service",
                classes="litellm-subtitle",
            )
            yield Select([], prompt="Ollama service", id="litellm-ollama-select")
            with Horizontal(classes="litellm-add-row"):
                yield Select(
                    [], prompt="Model", id="litellm-model-select", disabled=True
                )
                yield Button("Add model", id="litellm-add", variant="success")

        yield Static("", id="litellm-message", markup=False)

    def on_mount(self) -> None:
        options = list_ollama_services(self.infra)
        self.query_one("#litellm-ollama-select", Select).set_options(options)
        self._refresh()

    def _run(self, operation, callback, group: str) -> None:
        self._busy(True)
        app = self.app

        def finish(result):
            if self.is_attached:
                self._busy(False)
                callback(result)

        app.run_worker(
            lambda: app.call_from_thread(finish, operation()),
            thread=True,
            exclusive=True,
            group=group,
        )

    def _busy(self, busy: bool) -> None:
        for button in self.query(Button):
            button.disabled = busy

    def _refresh(self) -> None:
        self.query_one("#litellm-message", Static).update("Loading models…")
        self._run(lambda: list_models(self.service), self._show_models, "litellm-models")

    @on(Button.Pressed, "#litellm-refresh")
    def refresh_pressed(self) -> None:
        self._refresh()

    def _show_models(self, result) -> None:
        table = self.query_one("#litellm-models", DataTable)
        table.clear()
        self.models = (result.data or {}).get("models", []) if result.success else []
        for model in self.models:
            params = model.get("litellm_params", {}) or {}
            info = model.get("model_info", {}) or {}
            table.add_row(
                str(model.get("model_name", "-")),
                str(params.get("model", "-")),
                str(params.get("api_base", "-")),
                str(info.get("id", "-")),
            )
        self.query_one("#litellm-message", Static).update(result.message)

    @on(Select.Changed, "#litellm-ollama-select")
    def ollama_changed(self, event: Select.Changed) -> None:
        model_select = self.query_one("#litellm-model-select", Select)
        if event.value is Select.NULL:
            model_select.set_options([])
            model_select.disabled = True
            return
        options = list_models_for_ollama_service(self.infra, str(event.value))
        model_select.set_options(options)
        model_select.disabled = not options
        if not options:
            self.query_one("#litellm-message", Static).update(
                "Selected Ollama service has no pulled models yet."
            )

    @on(Button.Pressed, "#litellm-add")
    def add_pressed(self) -> None:
        ollama_select = self.query_one("#litellm-ollama-select", Select)
        model_select = self.query_one("#litellm-model-select", Select)
        if ollama_select.value is Select.NULL or model_select.value is Select.NULL:
            self.query_one("#litellm-message", Static).update(
                "Pick an Ollama service and a model."
            )
            return
        model_name = str(model_select.value)
        self.query_one("#litellm-message", Static).update(f"Adding {model_name}…")
        self._run(
            lambda: add_ollama_model(
                self.infra,
                self.service,
                model_name=model_name,
                ollama_uuid=str(ollama_select.value),
            ),
            self._after_add,
            "litellm-add",
        )

    def _after_add(self, result) -> None:
        self.query_one("#litellm-message", Static).update(result.message)
        if result.success:
            self._refresh()

    @on(Button.Pressed, "#litellm-remove")
    def remove_pressed(self) -> None:
        table = self.query_one("#litellm-models", DataTable)
        row = table.cursor_row
        if row is None or not (0 <= row < len(self.models)):
            self.query_one("#litellm-message", Static).update("Select a model row first.")
            return
        model_id = str((self.models[row].get("model_info", {}) or {}).get("id", ""))
        self.query_one("#litellm-message", Static).update("Removing model…")
        self._run(
            lambda: remove_model(self.service, model_id), self._after_remove, "litellm-remove"
        )

    def _after_remove(self, result) -> None:
        self.query_one("#litellm-message", Static).update(result.message)
        if result.success:
            self._refresh()


def settings(infra: Any, bundle: Any, service: Any) -> LiteLLMSettingsPanel:
    return LiteLLMSettingsPanel(infra, bundle, service)
