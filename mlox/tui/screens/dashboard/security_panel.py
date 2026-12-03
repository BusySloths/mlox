"""Project security workspace: firewall, tunnels, and an explicit bounded check."""

from __future__ import annotations

from typing import Optional

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Button, DataTable, Select, Static, TabbedContent, TabPane

from mlox.application.use_cases.security import check_common_tcp_ports
from .firewall_panel import FirewallPanel
from .model import SelectionInfo
from .tunnels_panel import TunnelsPanel
from .updates_panel import UpdatesPanel


class SecurityTestsPanel(Vertical):
    """User-triggered checks of common and registered service ports."""

    def compose(self) -> ComposeResult:
        yield Static(
            "Check common TCP ports and all registered service ports on the selected server. "
            "Results reflect access from this computer, including trusted IPs and temporary grants.",
            id="security-test-note",
        )
        with Horizontal(id="security-test-controls"):
            yield Select([], prompt="Choose server", id="security-test-server")
            yield Button("Check ports", id="security-test-run", variant="primary")
        table = DataTable(id="security-test-results", cursor_type="row")
        table.add_columns("Port", "Description", "Result", "Time")
        yield Static("Firewall access will be checked when the scan runs.", id="security-test-firewall", markup=False)
        yield table
        yield Static("Select a server and run the check when needed.", id="security-test-status")

    def on_mount(self) -> None:
        workspace = getattr(self.app, "workspace", None)
        infra = getattr(workspace, "infrastructure", None)
        options = []
        self._servers = {}
        for bundle in getattr(infra, "bundles", ()):
            server = getattr(bundle, "server", None)
            if server is None:
                continue
            ident = str(getattr(server, "uuid", getattr(server, "ip", "")))
            self._servers[ident] = server
            options.append((f"{getattr(bundle, 'name', ident)} · {getattr(server, 'ip', '')}", ident))
        self.query_one("#security-test-server", Select).set_options(options)

    @on(Button.Pressed, "#security-test-run")
    def run_check(self, _: Button.Pressed) -> None:
        selected = self.query_one("#security-test-server", Select).value
        server = self._servers.get(str(selected))
        if server is None:
            self.query_one("#security-test-status", Static).update("Choose a project server first.")
            return
        button = self.query_one("#security-test-run", Button)
        button.disabled = True
        self.query_one("#security-test-status", Static).update("Checking…")
        self.query_one("#security-test-firewall", Static).update("Checking firewall and client IP…")
        workspace = getattr(self.app, "workspace", None)
        infra = getattr(workspace, "infrastructure", None)
        services = [service for bundle in getattr(infra, "bundles", ())
                    if getattr(bundle, "server", None) is server
                    or (getattr(server, "uuid", None) is not None
                        and getattr(getattr(bundle, "server", None), "uuid", None) == server.uuid)
                    for service in getattr(bundle, "services", ())]

        def run() -> None:
            result = check_common_tcp_ports(server, services=services)
            self.app.call_from_thread(self._show_result, result)

        self.app.run_worker(run, thread=True, exclusive=True, group="security-check")

    def _show_result(self, result) -> None:
        self.query_one("#security-test-run", Button).disabled = False
        status = self.query_one("#security-test-status", Static)
        table = self.query_one("#security-test-results", DataTable)
        table.clear()
        if not result.success:
            self.query_one("#security-test-firewall", Static).update("Firewall access unavailable.")
            status.update(result.message)
            return
        self.query_one("#security-test-firewall", Static).update(result.data["firewall_access"])
        for row in result.data["ports"]:
            table.add_row(str(row["port"]), str(row["description"]), str(row["state"]), f"{row['milliseconds']} ms")
        status.update(result.message)


class SecurityPanel(Vertical):
    """Security workspace with the same hero, navigation, and stage layout as Operations."""

    selection: reactive[Optional[SelectionInfo]] = reactive(None)

    def compose(self) -> ComposeResult:
        with Horizontal(id="security-workspace"):
            with Vertical(id="security-nav"):
                yield Button("Firewall", id="security-nav-firewall", classes="security-nav-active")
                yield Button("Tunnels", id="security-nav-tunnels")
                yield Button("Port check", id="security-nav-tests")
                yield Button("Updates", id="security-nav-updates")
                yield Static("Protect\nConnect\nCheck", id="security-nav-footer")
            with Vertical(id="security-stage"):
                with Vertical(id="security-hero"):
                    yield Static("PROJECT SECURITY", id="security-eyebrow")
                    yield Static("Firewall", id="security-title")
                    yield Static("Firewall policy, temporary access, and private service tunnels.", id="security-subtitle")
                with TabbedContent(id="security-sections"):
                    with TabPane("Firewall", id="security-firewall-section"):
                        yield FirewallPanel(id="firewall-panel")
                    with TabPane("Tunnels", id="security-tunnels-section"):
                        yield TunnelsPanel(id="tunnels-panel")
                    with TabPane("Port check", id="security-tests-section"):
                        yield SecurityTestsPanel(id="security-tests-panel")
                    with TabPane("Updates", id="security-updates-section"):
                        yield UpdatesPanel(id="updates-panel")

    def on_mount(self) -> None:
        self._activate("firewall")
        self.watch_selection(self.selection)

    def watch_selection(self, selection: Optional[SelectionInfo]) -> None:
        if not self.is_mounted:
            return
        root = selection if selection and selection.type == "root" else None
        self.display = root is not None
        self.query_one(FirewallPanel).selection = root

    @on(Button.Pressed, "#security-nav-firewall")
    @on(Button.Pressed, "#security-nav-tunnels")
    @on(Button.Pressed, "#security-nav-tests")
    @on(Button.Pressed, "#security-nav-updates")
    def navigate(self, event: Button.Pressed) -> None:
        self._activate(str(event.button.id).removeprefix("security-nav-"))

    def _activate(self, section: str) -> None:
        self.query_one("#security-sections", TabbedContent).active = f"security-{section}-section"
        titles = {
            "updates": ("Updates", "Check and apply system and backend package updates."),
            "firewall": ("Firewall", "Control inbound access and temporary computer access."),
            "tunnels": ("Tunnels", "Reach selected services through local-only SSH tunnels."),
            "tests": ("Port check", "Check common and service TCP ports from this computer."),
        }
        title, subtitle = titles[section]
        self.query_one("#security-title", Static).update(title)
        self.query_one("#security-subtitle", Static).update(subtitle)
        for name in titles:
            self.query_one(f"#security-nav-{name}", Button).set_class(name == section, "security-nav-active")
