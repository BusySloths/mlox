# Jitsi Meet

The pinned stable-10741 stack runs web, Prosody, Jicofo and JVB. Only approved
**meeting organizers** can start meetings. Guests can join after an organizer
authenticates, without needing their own account. No organizer is provisioned
automatically; add one using the controls below. Internal component passwords
are generated per installation and persisted in the encrypted project and
private service.env.

Traefik serves HTTPS with its default self-signed certificate. Accept the
certificate in your browser before granting microphone/camera access. The web
URL works with the server IP and allocated HTTPS port. APP_HOSTNAME and the
standard APP_TLS_MODE / APP_TLS_SECRET_MANAGER_UUID / APP_TLS_SECRET_NAME
parameters support managed certificates and Let's Encrypt as for other catalog
apps (HTTP challenge also publishes TCP 80).

Allow the allocated HTTPS TCP and JVB UDP ports through the host firewall.
JVB listens and advertises the allocated UDP port and server IP directly;
Traefik handles HTTP and websocket signaling only. For NAT deployments the server
IP must be reachable by participants and the UDP port forwarded unchanged.
No XMPP or component administration ports are published.

Stop and removal preserve all four configuration volumes and deployment files.
Reusing the retained deployment restores its configuration; removal does not
delete stored data. There is no automatic backup/restore.

Upstream configuration:
https://github.com/jitsi/docker-jitsi-meet/tree/stable-10741

## Separate app proxy VPS

Keep the Jitsi instance in self-signed TLS mode. Set its Jitsi public URL
(${JITSI_PUBLIC_URL}, or the optional setup field) to the browser-facing origin,
for example https://meet.example.org (without the Jitsi VPS port). Run setup
again and restart the stack to regenerate its signaling configuration.

On the separate Traefik Gateway, route meet.example.org with Let's Encrypt to
https://JITSI_VPS_IP:ALLOCATED_HTTPS_PORT. Enable skip backend TLS verification
for this self-signed backend and set the backend Host override to JITSI_VPS_IP
(or the configured APP_HOSTNAME). The public certificate belongs on the gateway;
the internal HTTPS connection still uses the self-signed certificate. The JVB
UDP port remains on the Jitsi VPS and must be reachable directly by participants.

A certificate error while opening the domain requires checking the gateway's
certificate issuance, DNS, and ports 80/443. A failure only when joining can
also indicate signaling URLs pointing at the backend IP:port. The public URL
setting keeps Jitsi's advertised HTTPS/websocket origin on the gateway domain.

Container health includes all five containers after project reload. Docker
inspect output is normalized before interpreting states. Starting Compose
reports starting; health polling checks container states and HTTPS on the Jitsi
VPS. This local probe does not verify the remote gateway or a complete media call.


For installations created by earlier MLOX versions, updating MLOX and reopening
the project is enough to use the current health-check code; reinstalling the
Jitsi containers is not necessary. Health checks rebuild the expected container
mapping even when the saved project contains the original two-container map.
Run Check Health to refresh a persisted unknown state. An unhealthy result
includes individual container states; a failed HTTPS probe is reported separately.
Deployment configuration changes (such as the public signaling URL) still need
setup/reconciliation of the Compose stack and are separate from health detection.


## Meeting organizers

In the Jitsi settings panel, choose **Apply organizer access** for an existing
deployment created with open rooms. Set **Public meeting URL** to your gateway
origin (for example https://meet.example.org) when proxied. This regenerates the
stack's configuration and recreates containers, briefly interrupting meetings while preserving
volumes, account data and certificates. Wait for Check Health to succeed before
adding accounts. New deployments already require organizers.

Use **Add organizer**, **Reset password**, **Remove organizer**, and **Refresh
organizers** to manage the allowed accounts. Usernames start with a lowercase
letter and contain lowercase letters, digits, underscores or hyphens (64
characters maximum). Passwords require at least 12 characters. The CLI provides:

```sh
mlox service jitsi-organizer-access --name jitsi-stable-10741
mlox service jitsi-organizer-add --name jitsi-stable-10741 --username alice
mlox service jitsi-organizers --name jitsi-stable-10741
mlox service jitsi-organizer-password --name jitsi-stable-10741 --username alice
mlox service jitsi-organizer-remove --name jitsi-stable-10741 --username alice
```

Use your actual service name. Add/password commands prompt privately for the
organizer password; the usual project password is separate. Prefer the prompt
over passing --organizer-password in shell arguments.

Accounts use Jitsi's internal Prosody authentication, stored as password hashes
in the persistent jitsi-prosody volume. Organizer passwords are sent over SSH
through stdin with echo disabled and are not saved in MLOX project fields or
executor history. MLOX lists the accounts from Prosody rather than maintaining
another allowlist. Prosody public registration remains disabled by the pinned
image configuration. No extra container or public XMPP port is introduced.

Both the domain URL and direct IP:port deployment use the same authentication.
A guest arriving first waits for an organizer; guests can join a started meeting
without an account. This is a meeting-creation restriction, not a private attendee
allowlist. Removing/resetting an organizer blocks future authentication but does
not forcibly end current meetings or authenticated sessions. Automatic login is
disabled and organizer sessions have a one-hour lifetime.

This uses the pinned release's internal authentication. Upstream now recommends
JWT/SSO for new installations and deprecates the older secure-domain approach:
https://jitsi.github.io/handbook/docs/devops-guide/secure-domain/

Organizer password input waits for Prosody's password prompts, separately from
SSH sudo authentication. The command uses unbuffered prompts and no terminal
echo, so the organizer password cannot be consumed as a sudo password.
If provisioning fails, MLOX reports the management command's exit code and
redacted stdout/stderr. These diagnostics are in the MLOX result message;
the Prosody container log may only show its normal startup events.


Applying organizer access now verifies the generated Prosody main-domain
authentication, persistent-lobby/wait-for-organizer modules and Jicofo XMPP
authentication before reporting success. Missing/stale configuration produces
an error instead. The policy uses the built-in persistent_lobby and
muc_wait_for_host modules to hold guests server-side until an organizer joins,
in addition to Jicofo authentication. No custom authentication module is added.

The welcome page and prejoin screen remain public. To test meeting creation,
use a new room name in a private browser window with no organizer already in
the room. Existing rooms that an organizer has opened can accept guests by
design. After setting a public URL, config.js should advertise that origin for
BOSH/websocket signaling. If it still advertises an old IP:port, check whether
the gateway route targets the same Jitsi installation shown by Apply access.
