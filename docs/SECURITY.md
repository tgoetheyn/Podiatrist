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

The built-in server is plain HTTP. Bind it to `127.0.0.1` and place it behind an HTTPS reverse proxy when access from another machine is required. Do not expose port 9449 directly to an untrusted network.

Authentication uses PBKDF2-HMAC-SHA256 with 600,000 iterations and a random salt per user. Sessions expire after six hours and use HttpOnly, `SameSite=Strict` cookies. Login attempts are rate-limited. Sessions are memory-only, so a service restart invalidates them.

## Secrets and logs

Prefer `DISCORD_WEBHOOK` and `GITHUB_TOKEN` environment variables where appropriate. If secrets are stored in `config.json`, restrict that file to the service account.

Job logs can contain image names, filesystem paths, registry output, and other operational details. Keep `history.db` private with mode `0600`, and do not publish database files or log exports without reviewing them.

## Update safety

Real updates pull images and restart containers. Use `--dry-run` to perform pulls and checks without restarting services; tags are restored afterwards. `--force` overrides breaking-change blocks and should be used deliberately.

Cleanup after a real update is limited to `podman image prune -f` unless `--no-prune` is supplied. Podiatrist does not run `podman system prune -a -f`.

## Vulnerability reports

Use GitHub's private vulnerability reporting or contact the repository maintainer privately. Do not include credentials, private logs, or other sensitive data in a public issue.
