# Configuration and storage

## Application configuration

Podiatrist reads `config.json` beside the executables. Start with `config.example.json`; the real `config.json` is ignored by Git.

| Key | Default | Meaning |
|---|---|---|
| `compose_dir` | `../compose` relative to the app directory | Compose stack discovery directory. |
| `quadlet_dir` | `/etc/containers/systemd` | Quadlet unit discovery directory. |
| `discord_webhook` | `''` | Discord webhook; `DISCORD_WEBHOOK` overrides it. |
| `github_token` | `''` | GitHub API token; `GITHUB_TOKEN` overrides it. |
| `notify_success` | `false` | Send a Discord summary after fully successful runs. |
| `health_timeout` | `60` | Seconds to wait for health after an update. |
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

Sessions use random tokens in HttpOnly, `SameSite=Strict` cookies and expire after six hours. Sessions are held in memory, so restarting the web service requires logging in again.

## Job history

The default database is `history.db` beside the executables. It contains three tables:

- `jobs`: run metadata, options, timestamps, overall status, and errors.
- `job_targets`: per-target outcomes.
- `job_logs`: timestamped output lines and optional target association.

The database and WAL sidecars are created with mode `0600`. The web API exposes history only to authenticated users. The Jobs view filters to 30 days; it does not delete older records.

## Locking

`.update.lock` is an advisory lock that prevents simultaneous updates. It is runtime state and must not be committed.

## Local files excluded from Git

- `config.json`
- `.webgui_auth.json`
- `.env` and `.env.*`
- `history.db` and SQLite sidecars
- `.update.lock`
- logs, temporary files, and Python caches
