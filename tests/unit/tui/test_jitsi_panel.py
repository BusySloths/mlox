import asyncio
from types import SimpleNamespace

from textual.app import App
from textual.widgets import Button, DataTable, Input

from mlox.application.result import OperationResult
from mlox.tui.services.jitsi import JitsiPanel


class JitsiApp(App):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.workspace = SimpleNamespace(
            list_jitsi_organizers=lambda **kwargs: OperationResult(
                True, 0, "Organizers retrieved.", {"organizers": ["alice"]}),
            add_jitsi_organizer=self.add,
            apply_jitsi_organizer_access=self.apply,
        )

    def compose(self):
        yield JitsiPanel(SimpleNamespace(name="jitsi", public_url=""))

    def add(self, **kwargs):
        self.calls.append(kwargs)
        return OperationResult(True, 0, "Organizer added.")

    def apply(self, **kwargs):
        self.calls.append({"apply": kwargs})
        return OperationResult(True, 0, "Organizer access applied.")


async def exercise_panel():
    app = JitsiApp()
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        panel = app.query_one(JitsiPanel)
        panel._run = lambda operation: panel._finish(operation(app.workspace))
        panel.refresh_accounts()
        assert panel.query_one("#jitsi-organizers", DataTable).row_count == 1
        buttons = [panel.query_one("#" + name, Button) for name in
                   ("jitsi-apply", "jitsi-refresh", "jitsi-add", "jitsi-reset", "jitsi-remove")]
        assert len({button.region.y for button in buttons}) == 1
        assert [button.variant for button in buttons] == ["warning", "primary", "success", "warning", "error"]
        panel.query_one("#jitsi-public-url", Input).value = "https://meet.example.org"
        panel.apply_access()
        assert app.calls == [{"apply": {"name": "jitsi", "public_url": "https://meet.example.org"}}]
        panel._account_values("add", {"username": "alice", "password": "private-password", "confirm": "different"})
        assert len(app.calls) == 1
        panel._account_values("add", {"username": "alice", "password": "private-password", "confirm": "private-password"})
        assert app.calls[-1] == {"name": "jitsi", "username": "alice", "password": "private-password"}


def test_panel_applies_access_lists_accounts_and_checks_confirmation():
    asyncio.run(exercise_panel())
