"""Meeting organizer controls for Jitsi."""
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalScroll, Vertical
from textual.widgets import Button, DataTable, Input, Static

from mlox.tui.template_forms import TemplateFieldSpec, TemplateFormSpec, TemplateSetupDialog


class JitsiPanel(Vertical):
    DEFAULT_CSS = """
    JitsiPanel #jitsi-actions { height: auto; }
    JitsiPanel Button { margin-right: 1; width: auto; min-width: 0; }
    """

    def __init__(self, service):
        super().__init__()
        self.service = service

    def compose(self) -> ComposeResult:
        yield Static("Meeting organizers sign in to start meetings; guests wait for an organizer. "
                     "For an existing open deployment, apply organizer access first. "
                     "Applying access briefly restarts Jitsi containers.")
        yield Static("Public meeting URL: use your gateway HTTPS URL when proxied; leave blank for direct IP:port.")
        yield Input(value=self.service.public_url, placeholder="https://meet.example.org", id="jitsi-public-url")
        with HorizontalScroll(id="jitsi-actions"):
            yield Button("Apply access", id="jitsi-apply", variant="warning")
            yield Button("Refresh", id="jitsi-refresh", variant="primary")
            yield Button("Add organizer", id="jitsi-add", variant="success")
            yield Button("Reset password", id="jitsi-reset", variant="warning")
            yield Button("Remove organizer", id="jitsi-remove", variant="error")
        table = DataTable(id="jitsi-organizers")
        table.cursor_type = "row"
        table.add_column("Meeting organizers")
        yield table
        yield Static("Refresh to retrieve accounts from Jitsi.", id="jitsi-status")

    @on(Button.Pressed, "#jitsi-apply")
    def apply_access(self):
        public_url = self.query_one("#jitsi-public-url", Input).value.strip()
        self._run(lambda ws: ws.apply_jitsi_organizer_access(name=self.service.name, public_url=public_url))

    @on(Button.Pressed, "#jitsi-refresh")
    def refresh_accounts(self):
        self._run(lambda ws: ws.list_jitsi_organizers(name=self.service.name))

    def _account_form(self, action):
        fields = [TemplateFieldSpec("username", "Meeting organizer username",
                                    help="Lowercase letters, digits, underscores and hyphens; start with a letter.")]
        if action != "remove":
            fields += [TemplateFieldSpec("password", "Password (at least 12 characters)", kind="password"),
                       TemplateFieldSpec("confirm", "Confirm password", kind="password")]
        spec = TemplateFormSpec(
            title={"add": "Add meeting organizer", "reset": "Reset organizer password",
                   "remove": "Remove meeting organizer"}[action],
            fields=fields, materialize=lambda values, infra: values,
            description=("Removal prevents future logins; existing meetings and authenticated sessions continue."
                         if action == "remove" else "Organizers can start meetings; guests need no account."),
            submit_label={"add": "Add organizer", "reset": "Reset password", "remove": "Remove organizer"}[action],
        )
        self.app.push_screen(TemplateSetupDialog(spec), lambda values: self._account_values(action, values))

    @on(Button.Pressed, "#jitsi-add")
    def add_account(self):
        self._account_form("add")

    @on(Button.Pressed, "#jitsi-reset")
    def reset_password(self):
        self._account_form("reset")

    @on(Button.Pressed, "#jitsi-remove")
    def remove_account(self):
        self._account_form("remove")

    def _account_values(self, action, values):
        if values is None:
            return
        if action != "remove" and values["password"] != values["confirm"]:
            self.notify("Passwords do not match.", severity="error")
            return
        method = {"add": "add_jitsi_organizer", "reset": "reset_jitsi_organizer_password",
                  "remove": "remove_jitsi_organizer"}[action]
        params = {"name": self.service.name, "username": values["username"]}
        if action != "remove":
            params["password"] = values["password"]
        self._run(lambda ws: getattr(ws, method)(**params))

    def _run(self, operation):
        workspace = getattr(self.app, "workspace", None)
        if workspace is None:
            self.notify("Project workspace is unavailable.", severity="error")
            return
        for button in self.query(Button):
            button.disabled = True
        self.query_one("#jitsi-status", Static).update("Contacting Jitsi...")
        app = self.app

        def run():
            result = operation(workspace)
            app.call_from_thread(self._finish, result)

        app.run_worker(run, thread=True, exclusive=True, group=f"jitsi-organizers-{id(self)}")

    def _finish(self, result):
        if not self.is_attached:
            return
        for button in self.query(Button):
            button.disabled = False
        self.query_one("#jitsi-status", Static).update(result.message)
        if result.success and result.data and "organizers" in result.data:
            table = self.query_one("#jitsi-organizers", DataTable)
            table.clear()
            for username in result.data["organizers"]:
                table.add_row(username)
        if not result.success:
            self.notify(result.message, severity="error")


def settings(infra, bundle, service):
    return JitsiPanel(service)
