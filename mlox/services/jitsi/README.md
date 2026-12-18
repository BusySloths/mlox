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
