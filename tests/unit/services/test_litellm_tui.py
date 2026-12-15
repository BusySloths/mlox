import asyncio
from types import SimpleNamespace

from textual.app import App, ComposeResult
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Input, Select, Static

from mlox.application.use_cases import litellm as litellm_use_cases
from mlox.tui.services.litellm import LiteLLMSettingsPanel


class FakeClient:
    def __init__(self, address, api_key, **kwargs):
        self.address = address
        self.api_key = api_key

    def list_models(self):
        return [
            {
                "model_name": "tinyllama",
                "litellm_params": {
                    "model": "ollama/tinyllama",
                    "api_base": "https://10.0.0.5:11434",
                },
                "model_info": {"id": "model-1"},
            }
        ]

    def add_model(self, model_name, litellm_params):
        return {"model_id": "model-2"}

    def delete_model(self, model_id):
        return {}


def make_service():
    return SimpleNamespace(
        service_urls={"Service": "https://litellm.example:4000"},
        service_url="",
        api_key="master-key",
    )


def make_infra():
    ollama = SimpleNamespace(
        uuid="ollama-1",
        name="Ollama",
        service_config_id="ollama-0.40.22-docker",
        get_secrets=lambda: {
            "ollama_basic_auth": {
                "username": "admin",
                "password": "s3cr3t",
                "service_url": "https://10.0.0.5:11434",
            }
        },
    )
    bundle = SimpleNamespace(services=[ollama])
    return SimpleNamespace(bundles=[bundle])


def test_panel_lists_models_and_offers_the_ollama_picker(monkeypatch):
    monkeypatch.setattr(litellm_use_cases, "LiteLLMClient", FakeClient)

    async def exercise():
        panel = LiteLLMSettingsPanel(make_infra(), None, make_service())

        class TestApp(App):
            def compose(self) -> ComposeResult:
                yield panel

        async with TestApp().run_test() as pilot:
            await pilot.pause(0.3)
            table = panel.query_one("#litellm-models", DataTable)
            assert table.row_count == 1
            select = panel.query_one("#litellm-ollama-select", Select)
            assert select.value is not None or select._options  # options were populated

    asyncio.run(exercise())


def test_panel_adds_and_removes_a_model(monkeypatch):
    monkeypatch.setattr(litellm_use_cases, "LiteLLMClient", FakeClient)

    async def exercise():
        panel = LiteLLMSettingsPanel(make_infra(), None, make_service())

        class TestApp(App):
            def compose(self) -> ComposeResult:
                yield panel

        async with TestApp().run_test() as pilot:
            await pilot.pause(0.3)
            panel.query_one("#litellm-model-name", Input).value = "qwen2.5:0.5b"
            panel.query_one("#litellm-ollama-select", Select).value = "ollama-1"
            panel.add_pressed()
            await pilot.pause(0.3)
            # A successful add clears the input and re-triggers a model-list refresh.
            assert panel.query_one("#litellm-model-name", Input).value == ""
            assert "Models loaded." in str(panel.query_one("#litellm-message", Static).render())

            panel.query_one("#litellm-models", DataTable).cursor_coordinate = Coordinate(0, 0)
            panel.remove_pressed()
            await pilot.pause(0.3)
            assert "Models loaded." in str(panel.query_one("#litellm-message", Static).render())

    asyncio.run(exercise())


def test_panel_requires_model_name_and_ollama_selection(monkeypatch):
    monkeypatch.setattr(litellm_use_cases, "LiteLLMClient", FakeClient)

    async def exercise():
        panel = LiteLLMSettingsPanel(make_infra(), None, make_service())

        class TestApp(App):
            def compose(self) -> ComposeResult:
                yield panel

        async with TestApp().run_test() as pilot:
            await pilot.pause(0.3)
            panel.add_pressed()
            await pilot.pause(0.1)
            message = str(panel.query_one("#litellm-message", Static).render())
            assert "Enter a model name" in message

    asyncio.run(exercise())
