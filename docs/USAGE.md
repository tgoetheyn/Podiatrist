# Usage

## Targets

Podiatrist discovers:

- **Compose stacks:** directories containing a supported compose file below `compose_dir`.
- **Quadlet containers:** `.container` units below `quadlet_dir`.

Use a bare target name, or prefix it with `compose:` or `quadlet:` when names overlap. `*` and `--all` select every target.

```bash
./podman-mgmt list
./podman-mgmt update app-one app-two
./podman-mgmt update compose:media
./podman-mgmt update quadlet:proxy
./podman-mgmt update --all
```

## Update options

| Option | Meaning |
|---|---|
| `--dry-run`, `--check` | Pull and check images, restart nothing, and restore image tags afterwards. |
| `--force` | Update even when breaking changes are detected. |
| `--strict` | Also block when the breaking-change check is inconclusive. |
| `--no-prune` | Skip the final `podman image prune -f`. |
| `--schedule NAME` | Use the targets and options stored for a schedule. |

Each target goes through health check, pull, breaking-change checks, restart when allowed, and a post-update health check. Results are `ok`, `warn`, `blocked`, or `failed`. A lock file prevents concurrent updates.

Real updates restart services. Try `--dry-run` first.

## Web GUI

The web interface has four views:

- **Targets:** inspect target details, select targets, choose update options, and watch live output.
- **Jobs:** review runs from the last 30 days, including per-target outcomes and captured logs.
- **Schedules:** create schedules and edit their targets and options.
- **Settings:** configure Discord, GitHub, health timeouts, notifications, and repository mappings.

The Jobs view refreshes automatically. Times are displayed in `Europe/Brussels`.

## Breaking-change detection

When an image ID changes, Podiatrist:

1. Reads `org.opencontainers.image.version` labels.
2. Blocks major-version upgrades.
3. Scans GitHub release notes between the old and new versions for breaking-change language.

Repository resolution uses this order:

1. A `repos` entry for the image name without its tag.
2. A `repos` entry for the target name.
3. The image's `org.opencontainers.image.source` label.

Manage mappings with the CLI or Settings view:

```bash
./podman-mgmt config set-repo target-name owner/repository
./podman-mgmt config set-repo registry.example/owner/image:tag owner/repository
./podman-mgmt config set-repo target-name skip
./podman-mgmt config set-repo target-name auto
```

`skip` disables checks for that entry; `auto` removes the explicit mapping. Set `GITHUB_TOKEN` or use `config set-token` to reduce GitHub API rate limiting.

## Schedules

Schedules are systemd timer units and normally require root:

```bash
./podman-mgmt schedule create weekly --calendar "Sun 04:00"
./podman-mgmt schedule create checkday --interval 12h --targets app-one app-two --dry-run
./podman-mgmt schedule list
./podman-mgmt schedule enable weekly
./podman-mgmt schedule disable weekly
./podman-mgmt schedule run weekly
./podman-mgmt schedule delete weekly
```

Calendar expressions and intervals can be validated with `systemd-analyze calendar` and `systemd-analyze timespan`. Calendar timers use `Persistent=true` to catch up after downtime.

Generated units retain the compatibility names `podman-mgmt-<schedule>.service` and `.timer`.

## Notifications

Set a Discord webhook in Settings, with `config set-discord`, or through `DISCORD_WEBHOOK`. Notifications are sent for blocked updates, failures, and failed post-update health checks. Enable `notify_success` for success summaries.

## Job history

Update runs from the CLI, web GUI, and systemd timers are recorded in `history.db`. Each job stores its source, schedule, options, timestamps, overall result, per-target results, and log lines.

The web GUI shows jobs started during the last 30 days. Older records are retained but hidden by that view. History writes are best-effort: a database error is reported without stopping an update.
