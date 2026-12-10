# Forgejo

[Forgejo](https://forgejo.org/) is a self-hosted, open-source software forge:
private Git repositories, issues, pull requests and code review. MLOX deploys
the rootful `codeberg.org/forgejo/forgejo:17.0.2` image with SQLite storage.

## Deployment

The service reuses the curated application runtime (`catalog_apps`): each
installation has its own deployment directory, a socket-free Traefik proxy and
the same TLS modes (`self-signed` default, `managed`, `letsencrypt`); see
[the catalog README](../catalog_apps/README.md#tls). Two ports are allocated:

* **Web UI** (HTTPS via Traefik) — Forgejo's `ROOT_URL` is set to
  `https://<host>:<port>/`, so clone URLs shown by Forgejo are correct.
* **SSH** — Forgejo's built-in OpenSSH server, published directly for Git.

The web installer is locked, public registration is disabled and anonymous
browsing requires sign-in. On every start MLOX creates the administrator
account if it is missing. Its credentials are exported by the service secrets
as `forgejo_admin_credentials` (`username`, `password`, `url`, `ssh_url`).
The password, and the derived `SECRET_KEY`, `INTERNAL_TOKEN` and `JWT_SECRET`,
are written only to the private `service.env` (mode 600) and are passed to the
admin command through the container environment, not the command line.

CLI example (quote the literal placeholders):

```sh
mlox service add --server-ip SERVER --template-id forgejo-17.0.2-docker \
  --param '${APP_TLS_MODE}=self-signed'
```

## Using Forgejo repositories with the GitHub repository service

The `github-repo-0.1-beta-docker` service also clones from Forgejo:

* **Private repositories (recommended):** use the SSH remote with the published
  SSH port, e.g. `ssh://git@SERVER:SSH_PORT/owner/repo.git` (in the TUI form,
  set *Git host* to `SERVER:SSH_PORT`). After setup, copy the generated deploy
  key into the Forgejo repository under *Settings > Deploy keys*, then clone.
* **Public HTTPS clones** need a certificate the server's Git trusts
  (`managed` or `letsencrypt`); with the self-signed default Git rejects the
  certificate, so use the SSH remote instead.

## Data

Stop and removal preserve the `forgejo-data` volume (repositories, database,
configuration) and the deployment directory, as for catalog apps. Back up the
volume before upgrades or removal.

## Tests

Unit tests: `tests/unit/services/test_forgejo_service.py`. The integration test
`tests/integration/test_service_forgejo.py` needs a Multipass host (see the
catalog README): it checks HTTPS, the admin login, restart idempotency and a
private SSH clone through the GitHub repository service.
