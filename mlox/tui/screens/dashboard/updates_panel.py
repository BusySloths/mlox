"""Explicit, worker-backed package maintenance in the Security workspace."""

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Input, Select, Static

from mlox.contracts.servers import supported_update_scopes


class UpdatesPanel(Vertical):
    DEFAULT_CSS = """
    UpdatesPanel { height: 1fr; }
    UpdatesPanel .update-controls { height: 3; margin-bottom: 1; }
    UpdatesPanel Select { width: 1fr; }
    UpdatesPanel Input { width: 1fr; }
    UpdatesPanel #update-note, UpdatesPanel #update-status { height: auto; margin-bottom: 1; }
    UpdatesPanel DataTable { height: 1fr; }
    """

    def compose(self) -> ComposeResult:
        yield Static(
            "Update installed packages from configured repositories. System and backend packages are separate. "
            "Services may restart; reboots and release migrations are never automatic.",
            id="update-note", markup=False,
        )
        with Horizontal(classes="update-controls"):
            yield Select([], prompt="Choose server", id="update-server")
            yield Button("Check updates", id="update-check", variant="primary")
        with Horizontal(classes="update-controls"):
            yield Select([], prompt="Choose a server first", id="update-scope", disabled=True)
            yield Input(placeholder="Package names, separated by spaces; empty = all in scope", id="update-packages")
            yield Button("Apply updates", id="update-apply", variant="warning", disabled=True)
        table = DataTable(id="update-results", cursor_type="row")
        table.add_columns("Scope", "Package", "Installed", "Available", "Held")
        yield table
        yield Static("Choose a server and check for updates.", id="update-status", markup=False)

    def on_mount(self) -> None:
        self._checked_server = None
        self._busy = False
        self._servers = {}
        self._refresh_servers()

    def _refresh_servers(self) -> None:
        workspace = getattr(self.app, "workspace", None)
        options = []
        self._servers = {}
        for bundle in getattr(getattr(workspace, "infrastructure", None), "bundles", ()):
            server = bundle.server
            if not supported_update_scopes(server):
                continue
            ident = str(server.uuid)
            self._servers[ident] = server
            options.append((f"{bundle.name} · {server.ip}", ident))
        self.query_one("#update-server", Select).set_options(options)

    @on(Select.Changed, "#update-server")
    def server_changed(self) -> None:
        self._checked_server = None
        server = self._servers.get(str(self.query_one("#update-server", Select).value))
        scopes = supported_update_scopes(server)
        options = [(scope.capitalize(), scope) for scope in scopes]
        if len(scopes) == 2:
            options.append(("Both", "all"))
        selector = self.query_one("#update-scope", Select)
        selector.set_options(options)
        selector.value = scopes[0] if scopes else Select.BLANK
        selector.disabled = not bool(scopes)
        self.query_one("#update-apply", Button).disabled = True
        self.query_one("#update-results", DataTable).clear()
        self.query_one("#update-status", Static).update("Check the selected server before applying updates.")

    @on(Button.Pressed, "#update-check")
    @on(Button.Pressed, "#update-apply")
    def run_update(self, event: Button.Pressed) -> None:
        if self._busy:
            return
        selected = str(self.query_one("#update-server", Select).value)
        server = self._servers.get(selected)
        if server is None:
            self.query_one("#update-status", Static).update("Choose an updatable server first.")
            return
        ip = server.ip
        apply = event.button.id == "update-apply"
        if apply and self._checked_server != selected:
            return
        workspace = self.app.workspace
        scope = str(self.query_one("#update-scope", Select).value)
        packages = self.query_one("#update-packages", Input).value.split() or None
        self._busy = True
        for selector in ("#update-check", "#update-apply", "#update-server", "#update-scope", "#update-packages"):
            self.query_one(selector).disabled = True
        self.query_one("#update-status", Static).update("Applying updates…" if apply else "Checking repositories…")

        def run():
            from mlox.application.result import OperationResult
            try:
                result = (workspace.apply_server_updates(ip=ip, scope=scope, packages=packages)
                          if apply else workspace.check_server_updates(ip=ip))
            except Exception as exc:
                result = OperationResult(False, 12, f"Package maintenance failed: {exc}")
            self.app.call_from_thread(self._show_result, selected, result)

        self.app.run_worker(run, thread=True, exclusive=True, group="server-updates")

    def _show_result(self, selected, result) -> None:
        self._busy = False
        for selector in ("#update-check", "#update-server", "#update-scope", "#update-packages"):
            self.query_one(selector).disabled = False
        self._checked_server = selected if result.success else None
        self.query_one("#update-apply", Button).disabled = not result.success
        table = self.query_one("#update-results", DataTable)
        table.clear()
        status = result.message
        if result.success:
            for package in result.data["packages"]:
                table.add_row(package["scope"], package["name"], package["installed"],
                              package["candidate"], "Yes" if package["held"] else "")
            if result.data["fixes"]:
                status += "\nCompatibility steps: " + "; ".join(fix["description"] for fix in result.data["fixes"])
        self.query_one("#update-status", Static).update(status)
