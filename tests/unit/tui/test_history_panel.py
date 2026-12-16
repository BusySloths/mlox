"""Tests for the execution history panel."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

from textual.app import App, ComposeResult
from textual.widgets import Button

from mlox.tui.screens.dashboard.history_panel import HistoryPanel
from mlox.tui.screens.dashboard.model import SelectionInfo


class HistoryTestApp(App):
    CSS_PATH = Path(__file__).resolve().parents[3] / "mlox/tui/tui.tcss"

    def compose(self) -> ComposeResult:
        yield HistoryPanel(id="selection-history")

    def copy_to_clipboard(self, text: str) -> None:
        self.copied_text = text


def test_copy_history_button_copies_entries_to_clipboard():
    async def exercise():
        app = HistoryTestApp()
        service = SimpleNamespace(
            name="svc",
            exec=SimpleNamespace(
                history=[
                    {
                        "timestamp": "2026-12-16T10:00:00",
                        "action": "setup",
                        "status": "ok",
                        "output": "done",
                    }
                ]
            ),
        )
        async with app.run_test() as pilot:
            panel = app.query_one(HistoryPanel)

            panel.query_one("#history-copy", Button).press()
            await pilot.pause()
            assert "No history" in str(panel.status.render())

            panel.selection = SelectionInfo(type="service", service=service)
            await pilot.pause()
            assert panel.table.row_count == 1

            panel.query_one("#history-copy", Button).press()
            await pilot.pause()
            assert "2026-12-16T10:00:00" in app.copied_text
            assert "setup" in app.copied_text
            assert "copied" in str(panel.status.render())

    asyncio.run(exercise())


def test_copy_history_is_cleared_when_selection_changes():
    async def exercise():
        app = HistoryTestApp()
        service = SimpleNamespace(
            name="svc",
            exec=SimpleNamespace(
                history=[
                    {
                        "timestamp": "2026-12-16T10:00:00",
                        "action": "setup",
                        "status": "ok",
                        "output": "done",
                    }
                ]
            ),
        )
        async with app.run_test() as pilot:
            panel = app.query_one(HistoryPanel)
            panel.selection = SelectionInfo(type="service", service=service)
            await pilot.pause()

            panel.selection = SelectionInfo(type="empty")
            await pilot.pause()

            panel.query_one("#history-copy", Button).press()
            await pilot.pause()
            assert "No history" in str(panel.status.render())

    asyncio.run(exercise())
