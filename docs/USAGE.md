# Usage

## Podman apps and targets

Podiatrist discovers:

- **Compose stacks:** directories containing a supported compose file below `compose_dir`.
- **Quadlet containers:** `.container` units below `quadlet_dir`.

Use a bare target name, or prefix it with `compose:` or `quadlet:` when names overlap. `compose:*` selects every Compose app, `quadlet:*` selects every Quadlet app, and `*` or `--all` selects every target.

```bash
./podman-mgmt list
./podman-mgmt update app-one app-two
./podman-mgmt update compose:media
./podman-mgmt update quadlet:proxy
./podman-mgmt update 'compose:*'
./podman-mgmt update 'quadlet:*'
./podman-mgmt update --all
```

## Update options

| Option | Meaning |
|---|---|
| `--dry-run`, `--check` | Pull and check images, restart nothing, and restore image tags afterwards. |
| `--force` | Update even when breaking changes are detected. |
| `--strict` | Also block when the breaking-change check is inconclusive. |
| `--no-prune` | Skip the targeted old-image cleanup that is enabled by default. |
| `--schedule NAME` | Use the targets and options stored for a schedule. |

Each target goes through health check, pull, breaking-change checks, restart when allowed, and a post-update health check. Results are `ok`, `warn`, `blocked`, or `failed`. A lock file prevents concurrent updates.

After a real update, cleanup is enabled by default. Only targets finishing `ok` or `warn` are eligible, and only their superseded image IDs are candidates. Podiatrist keeps an image when it is still current for any configured app or used by any container. Dry-run, blocked, and failed targets are not cleaned up, and Podiatrist never runs a global image or system prune. Use `--no-prune` to skip cleanup.

Real updates restart services. Try `--dry-run` first.

## Web GUI

The web interface has four views:

- **Podman Apps:** search apps, see repository-status badges, inspect one app detail at a time, edit repository mappings, select apps, choose update options, and watch live output.
- **Jobs:** review the 30-day history view, including per-target outcomes and captured logs.
- **Schedules:** create schedules and edit their names, calendar specs, targets, and options. Hover over options for explanations.
- **Settings:** configure Discord, GitHub, health timeouts, and notifications.

The Jobs view refreshes automatically. Times are displayed in `Europe/Brussels`.

## Web password reset

Reset an existing web GUI user's password from the CLI; there is no web endpoint for this operation:

```bash
./podman-mgmt reset-password admin
```

The command prompts for the new password twice without echoing it and requires at least eight characters. Use `--auth-file PATH` only for a non-default credential store. Restart `podman-mgmt-web.service` after resetting to invalidate existing in-memory sessions.

## Breaking-change detection

When an image ID changes, Podiatrist:

1. Reads `org.opencontainers.image.version` labels.
2. Blocks major-version upgrades.
3. Scans GitHub release notes between the old and new versions for breaking-change language.

Repository resolution uses this order:

1. A `repos` entry for the image name without its tag.
2. A `repos` entry for the full image string, including its tag.
3. A `repos` entry for the target name.
4. The image's `org.opencontainers.image.source` label.

Expand an app in **Podman Apps** to edit its default repository mapping. **Fetch gitrepo** reads the local images' `org.opencontainers.image.source` labels and fills the field without saving; review the suggestion and click **Save Mapping**. Saving verifies that the GitHub repository exists before changing the configuration; a missing repository or network failure leaves the previous mapping unchanged. Leave the field empty and save to restore automatic detection, or enter `skip` to disable checks for the app. Empty and `skip` values do not require GitHub verification.

App rows show **Repo mapped**, **Partial repo mapping**, **No repo mapping**, or **Checks skipped** using the effective explicit mappings for the app and its images. "No repo mapping" means no explicit mapping is configured; automatic detection from image source labels may still provide a repository during update checks.

Opening an app detail closes the previously open detail. Clicking the open app's row closes it, and a refresh preserves only the currently open detail.

Manage app defaults in the Podman Apps details and image-specific overrides with the CLI:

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
./podman-mgmt schedule create compose-weekly --calendar "Sun 04:00" --targets 'compose:*'
./podman-mgmt schedule create quadlet-check --interval 12h --targets 'quadlet:*' --dry-run
./podman-mgmt schedule create no-cleanup --calendar "Sun 04:00" --no-prune
./podman-mgmt schedule list
./podman-mgmt schedule enable weekly
./podman-mgmt schedule disable weekly
./podman-mgmt schedule run weekly
./podman-mgmt schedule delete weekly
```

Calendar expressions and intervals can be validated with `systemd-analyze calendar` and `systemd-analyze timespan`. Calendar timers use `Persistent=true` to catch up after downtime.

Schedule forms offer **All**, **Compose** (`compose:*`), and **Quadlet** (`quadlet:*`) selectors. Selecting Compose or Quadlet automatically selects all current apps of that type. A fully selected group is saved as its dynamic `compose:*` or `quadlet:*` target; changing individual apps saves the resulting explicit subset instead. Groups can be combined, and **All** overrides the other selections. **Remove old images** controls the targeted cleanup described above and is enabled by default; `schedule create --no-prune` disables it, and `update --no-prune` overrides a schedule's setting for that run.

Expand a schedule in the web GUI to rename it or change its calendar spec. Renaming also moves the generated systemd units and preserves the timer's enabled/active state. Calendar changes are validated before saving, and an active timer is restarted to apply the new expression.

Generated units retain the compatibility names `podman-mgmt-<schedule>.service` and `.timer`.

## Notifications

Set a Discord webhook in Settings, with `config set-discord`, or through `DISCORD_WEBHOOK`. Use **Test** in Settings to send a test message with the entered URL without saving it, or with the saved webhook when the field is blank. Notifications are sent for blocked updates, failures, and failed post-update health checks. Enable `notify_success` for success summaries.

## Job history

Update runs from the CLI, web GUI, and systemd timers are recorded in `history.db`. Each job stores its source, schedule, options, timestamps, overall result, per-target results, and log lines.

The web GUI shows jobs started during the last 30 days. Older records are retained but hidden by that view. History writes are best-effort: a database error is reported without stopping an update.
