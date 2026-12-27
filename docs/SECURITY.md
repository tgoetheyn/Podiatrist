# Security and privacy

## Public repository hygiene

This repository contains application source, generic examples, and documentation only. It must not contain real configuration, credentials, job history, or host-specific runtime data.

The following local files are excluded by `.gitignore`:

- `config.json`, which may contain webhook URLs and API tokens
- `.webgui_auth.json`, which contains password hashes and salts
- `history.db` and its sidecars, which contain operational logs
- `.env` files, lock files, logs, and temporary files

Use `config.example.json` for new installations. Never paste real secrets into issues, documentation, examples, or commit messages.

## Web access

The built-in server is plain HTTP. By default it binds to `0.0.0.0` (all interfaces) with LAN HTTP mode enabled (`allow_insecure_http: true`): plain-HTTP login from other machines using a host-only `podiatrist_session` cookie without `Secure`. Passwords, session tokens, and API data then travel unencrypted and can be intercepted, and the unauthenticated first-run setup endpoint is reachable from the network until an administrator account is created. Use this mode only on a trusted LAN and never expose the port to the internet. The setting is read at startup, requires a restart to change, and cannot be changed through the web API.

For a secure setup, set `allow_insecure_http: false` in `config.json`, bind to `127.0.0.1`, and place the server behind an HTTPS reverse proxy for remote access. Browsers reject `Secure` cookies over remote plain HTTP. Chromium permits them on `http://localhost` for local use, but not on `http://127.0.0.1`; use `localhost` rather than the IP address for local access in secure mode.

## Authentication

Authentication uses PBKDF2-HMAC-SHA256 with 600,000 iterations and a random salt per user. Sessions expire server-side after six hours. Secure mode (`allow_insecure_http: false`) uses the host-only `__Host-podiatrist_session` cookie with `Secure`, `Path=/`, `HttpOnly`, `SameSite=Strict`, and a six-hour `Max-Age`. LAN HTTP mode (the default) uses `podiatrist_session` with the same protections except `Secure`. Logout clears both the server-side session and the active mode's cookie. Login attempts are rate-limited. Sessions are memory-only, so a service restart invalidates them.

First-run setup (`POST /api/setup`) is unauthenticated by design but only works while no users exist, is rate-limited per IP like login, and is refused while the credential store is unreadable: if `.webgui_auth.json` exists but cannot be parsed, the server fails closed — login and setup stay disabled and a warning is printed at startup — instead of treating a corrupt file as "no users". All responses carry `Content-Security-Policy`, `X-Content-Type-Options`, `X-Frame-Options`, and `Referrer-Policy` headers, and unexpected server errors are logged server-side while clients receive a generic message.

Reset an existing user's password only from the CLI with `./podman-mgmt reset-password USERNAME`. The command prompts without echoing the new password. Restart `podman-mgmt-web.service` afterwards to invalidate sessions that were already logged in.

## Secrets and logs

Prefer `DISCORD_WEBHOOK` and `GITHUB_TOKEN` environment variables where appropriate. `config.json` is written with mode `0600` because it can contain secrets; keep it restricted to the service account.

Job logs can contain image names, filesystem paths, registry output, and other operational details. Keep `history.db` private with mode `0600`, and do not publish database files or log exports without reviewing them.

## Update safety

Real updates pull images and restart containers. Use `--dry-run` to perform pulls and checks without restarting services; tags are restored afterwards. `--force` overrides breaking-change blocks and should be used deliberately.

Cleanup after a real update removes only superseded image IDs recorded for targets that finished `ok` or `warn`. It skips dry-run, blocked, and failed targets; images still current for any configured app; and images used by any container. Removal is by image ID without a global prune or force flag. If Podiatrist cannot establish which images are current, it aborts cleanup rather than guessing. Use `--no-prune` or disable **Remove old images** in a schedule to opt out.

## Vulnerability reports

Use GitHub's private vulnerability reporting or contact the repository maintainer privately. Do not include credentials, private logs, or other sensitive data in a public issue.
