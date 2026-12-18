# Jitsi Meet

The pinned stable-10741 stack runs web, Prosody, Jicofo and JVB with open
rooms: anyone with the URL can start or join a meeting. No administrator is
provisioned. Internal component passwords are generated per installation and
persisted in the encrypted project and private service.env.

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
