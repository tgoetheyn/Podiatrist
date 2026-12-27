# Configuration and storage

## Application configuration

Podiatrist reads `config.json` beside the executables. Start with `config.example.json`; the real `config.json` is ignored by Git. Because it can contain the Discord webhook and GitHub token, it is written with mode `0600` on every save (and by the installer); keep it restricted to the service account.

| Key | Default | Meaning |
|---|---|---|
| `compose_dir` | `../compose` relative to the app directory | Compose stack discovery directory. |
| `quadlet_dir` | `/etc/containers/systemd` | Quadlet unit discovery directory. |
| `discord_webhook` | `''` | Discord webhook; `DISCORD_WEBHOOK` overrides it. |
| `github_token` | `''` | GitHub API token; `GITHUB_TOKEN` overrides it. |
| `notify_success` | `false` | Send a Discord summary after fully successful runs. |
| `health_timeout` | `60` | Seconds to wait for health after an update. |
| `allow_insecure_http` | `true` | LAN HTTP mode: plain-HTTP login and non-`Secure` session cookies for a trusted LAN. Set to `false` for Secure cookies, e.g. behind an HTTPS reverse proxy. Read at startup; requires a restart to change. |
| `repos` | `{}` | Image or target to GitHub repository mappings, or `skip`. |
| `schedules` | `{}` | Schedule definitions managed by the CLI or web GUI. |

Use absolute paths for custom discovery directories. Environment variables are preferable for secrets when process-environment access is appropriately restricted.

## Environment variables

| Variable | Purpose |
|---|---|
| `DISCORD_WEBHOOK` | Override the configured Discord webhook. |
| `GITHUB_TOKEN` | Override the configured GitHub token. |
| `PODMAN_MGMT_HISTORY_DB` | Override the default job-history database path. |

## Authentication storage

Web credentials are stored separately in `.webgui_auth.json`, not in `config.json`. Each password has a random salt and a PBKDF2-HMAC-SHA256 hash with 600,000 iterations. The file is written with mode `0600`.

Sessions use random, memory-only tokens and expire six hours after login. The LAN and secure cookie formats, including HTTPS requirements and the security tradeoffs of `allow_insecure_http`, are described in [Security](SECURITY.md). Restarting the web service invalidates all sessions.

## Schedule storage

Each entry under `schedules` stores its name as the mapping key, a `calendar` or `interval`, `targets`, `dry_run`, `force`, `strict`, `prune`, and `enabled`. `prune` defaults to `true` when absent, including schedules created by older versions. It controls only the targeted old-image cleanup described in [Usage](USAGE.md); `update --no-prune` overrides it for an individual run.

## Job history

The default database is `history.db` beside the executables. It contains three tables:

- `jobs`: run metadata, options, timestamps, overall status, and errors.
- `job_targets`: per-target outcomes.
- `job_logs`: timestamped output lines and optional target association.

The database and WAL sidecars are created with mode `0600`. The web API exposes history only to authenticated users. The Jobs view shows the last 30 days; older records are retained but hidden.

## Locking

`.update.lock` is an advisory lock that prevents simultaneous updates. It is runtime state and must not be committed.

## Local files excluded from Git

- `config.json`
- `.webgui_auth.json`
- `.env` and `.env.*`
- `history.db` and SQLite sidecars
- `.update.lock`
- logs, temporary files, and Python caches
