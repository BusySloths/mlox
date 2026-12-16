"""Service log viewer panel."""

from __future__ import annotations

from typing import Optional

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal
from textual.reactive import reactive
from textual.widgets import Button, Input, Select, Static
from mlox.logs import supports_logs

try:
    from textual.widgets import Log as LogWidget
except ImportError:  # pragma: no cover - fallback for older textual releases
    from textual.widgets import TextLog as LogWidget  # type: ignore

from .model import SelectionInfo, log_target_for_selection


class LogPanel(Container):
    """On-demand viewer for service and server logs."""

    selection: reactive[Optional[SelectionInfo]] = reactive(None)

    def __init__(self, *children, **kwargs) -> None:
        super().__init__(*children, **kwargs)
        self._request_generation = 0
        self._current_logs = ""

    def compose(self) -> ComposeResult:
        yield Static("LOGS", id="log-heading", classes="activity-heading")
        with Horizontal(id="log-controls"):
            yield Select(options=[], prompt="Log source", id="log-label")
            yield Input(
                placeholder="Lines", id="log-tail", value="200",
                tooltip="Number of lines to fetch",
            )
            yield Button("Fetch logs", id="log-fetch", variant="success")
            yield Button("Copy logs", id="log-copy")
        yield LogWidget(id="log-output", highlight=True)
        yield Static("", id="log-status")

    @property
    def label_input(self) -> Select:
        return self.query_one("#log-label", Select)

    @property
    def tail_input(self) -> Input:
        return self.query_one("#log-tail", Input)

    @property
    def log_output(self) -> LogWidget:
        return self.query_one(LogWidget)

    @property
    def status(self) -> Static:
        return self.query_one("#log-status", Static)

    def on_mount(self) -> None:
        self.tail_input.border_title = "Lines"
        self.status.update(
            "Select a server or service that supports logs."
        )

    def watch_selection(self, selection: Optional[SelectionInfo]) -> None:
        self._request_generation += 1
        self.query_one("#log-fetch", Button).disabled = False
        target = log_target_for_selection(selection)
        self.query_one("#log-heading", Static).update(
            "SERVER LOGS" if selection and selection.type == "server" else "SERVICE LOGS"
        )
        if supports_logs(target):
            labels = list(target.log_labels())
            if labels:
                options = [(label, label) for label in labels]
                self.label_input.set_options(options)
                self.label_input.value = labels[0]
                if not self._show_cached_logs(selection, labels[0]):
                    self._current_logs = ""
                    self.log_output.clear()
                    self.status.update("Ready to fetch logs for the selected source.")
            else:
                self.label_input.set_options([])
                self.label_input.clear()
                self._current_logs = ""
                self.log_output.clear()
                self.status.update("No log sources available for this selection.")
        else:
            self.label_input.set_options([])
            self.label_input.clear()
            self.status.update(
                "Select a server or service that supports logs."
            )
            self._current_logs = ""
            self.log_output.clear()

    @on(Select.Changed, "#log-label")
    def handle_source_changed(self, event: Select.Changed) -> None:
        if event.value != self.label_input.value:
            return
        self._request_generation += 1
        self.query_one("#log-fetch", Button).disabled = False
        label = event.value if isinstance(event.value, str) else ""
        if label and supports_logs(log_target_for_selection(self.selection)):
            if not self._show_cached_logs(self.selection, label):
                self._current_logs = ""
                self.log_output.clear()
                self.status.update("Ready to fetch logs for the selected source.")

    @on(Button.Pressed, "#log-fetch")
    def handle_fetch(self, _: Button.Pressed) -> None:  # pragma: no cover - UI callback
        selection = self.selection
        target = log_target_for_selection(selection)
        if not supports_logs(target):
            self.status.update("Select a server or service that supports logs.")
            return
        bundle = selection.bundle
        server = target if selection.type == "server" else getattr(bundle, "server", None)
        if not server:
            self.status.update("Associated server information is missing.")
            return
        raw_label = self.label_input.value
        label = raw_label.strip() if isinstance(raw_label, str) else ""
        labels = list(target.log_labels())
        if not label:
            if labels:
                label = labels[0]
            else:
                self.status.update("No log sources available for this selection.")
                return
        try:
            tail = int(self.tail_input.value.strip() or "200")
        except ValueError:
            self.status.update("Enter a positive number of lines.")
            return
        if tail <= 0:
            self.status.update("Enter a positive number of lines.")
            return

        self._request_generation += 1
        generation = self._request_generation
        self.query_one("#log-fetch", Button).disabled = True
        self.status.update(f"Fetching logs for '{label}'…")

        def fetch_logs() -> None:
            try:
                with server.get_server_connection() as conn:
                    logs = target.log_tail(conn, label=label, tail=tail)
            except Exception as exc:  # pragma: no cover - network/IO heavy
                self.app.call_from_thread(
                    self._finish_fetch, generation, "", f"Failed to fetch logs: {exc}"
                )
                return
            self.app.call_from_thread(self._finish_fetch, generation, logs, None)

        self.app.run_worker(fetch_logs, thread=True, exclusive=True, group="log-fetch")

    def _finish_fetch(self, generation: int, logs: str, error: str | None) -> None:
        if generation != self._request_generation or not self.is_mounted:
            return
        self.query_one("#log-fetch", Button).disabled = False
        self._show_logs(logs, error)

    def _show_logs(self, logs: str, error: str | None) -> None:
        if error:
            self.status.update(error)
            return
        self._current_logs = logs
        self.log_output.clear()
        for line in logs.splitlines():
            self.log_output.write_line(line)
        self.status.update("Logs updated." if logs else "No log lines returned.")

    @on(Button.Pressed, "#log-copy")
    def handle_copy(self, _: Button.Pressed) -> None:  # pragma: no cover - UI callback
        if not self._current_logs:
            self.status.update("No logs to copy yet.")
            return
        self.app.copy_to_clipboard(self._current_logs)
        self.status.update("Logs copied to clipboard.")

    def _show_cached_logs(self, selection: SelectionInfo, label: str) -> bool:
        if not selection or selection.type != "service":
            return False
        service = selection.service
        if not service:
            return False
        compose_map = getattr(service, "compose_service_names", {}) or {}
        container = compose_map.get(label)
        executor = getattr(service, "exec", None)
        if not executor:
            return False
        history = getattr(executor, "history", [])
        records = history if isinstance(history, list) else list(history)
        for entry in reversed(records):
            if not isinstance(entry, dict):
                continue
            metadata = entry.get("metadata") or {}
            if (
                entry.get("action") == "docker_service_log_tails"
                or metadata.get("log_source") == "docker"
            ):
                if container and metadata.get("service_name") != container:
                    continue
            elif metadata.get("log_source") == "kubernetes":
                if label not in service.log_labels():
                    continue
            else:
                continue
            logs = str(entry.get("output", ""))
            self._current_logs = logs
            self.log_output.clear()
            for line in logs.splitlines() or [""]:
                self.log_output.write_line(line)
            timestamp = entry.get("timestamp")
            suffix = f" from {timestamp}" if timestamp else ""
            self.status.update(f"Showing cached logs{suffix}. Use Fetch to refresh.")
            return True
        return False
