# Podiatrist

<p align="center">
  <img src="webgui/assets/podiatrist-logo.jpg" alt="Podiatrist logo" width="360">
</p>

[![CI](https://github.com/tgoetheyn/Podiatrist/actions/workflows/ci.yml/badge.svg)](https://github.com/tgoetheyn/Podiatrist/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A self-hosted web dashboard for managing Podman container updates, with compose and Quadlet support, breaking-change detection, health checks, scheduling, Discord notifications, secure login, and SQLite job history.

**Keep your Podman containers healthy, updated, and on their feet.**

Podiatrist combines update management for `podman-compose` stacks and Quadlet containers in one Python application. It can run from the command line, through its web GUI, or automatically through systemd timers.

![Podiatrist web GUI: Podman apps with compose and Quadlet targets, repository-status badges, and update controls](docs/screenshot.png)

## Features

- Compose stack and Quadlet container discovery
- Breaking-change detection using image versions and GitHub release notes
- Clear mapped, partial, missing, and skipped repository-status indicators
- Health checks before and after updates
- Dry-run mode that restores image tags without restarting containers
- Scheduled updates through systemd timers
- Discord notifications for blocked or failed updates
- Secure six-hour login sessions, with HTTPS and trusted-LAN options
- Targeted cleanup of superseded images after successful updates
- SQLite job history with per-target outcomes and logs; the web view covers 30 days
- Python standard library only; no runtime packages to install

## Quick start

Requirements: Python 3.9+, Podman, and systemd. Compose stacks also require `podman-compose`.

```bash
git clone https://github.com/tgoetheyn/Podiatrist.git
cd Podiatrist
cp config.example.json config.json

# Review config.json, then discover targets:
./podman-mgmt list

# Start the web GUI (default: LAN HTTP mode on all interfaces):
./podman-mgmt-web --port 9449
```

Open `http://localhost:9449` — or `http://<host-ip>:9449` from another machine — and create the initial administrator account.

By default the GUI runs in LAN HTTP mode: plain HTTP on all interfaces with non-`Secure` cookies and unencrypted login traffic. Use it only on a trusted LAN and never expose the port to the internet. For a secure setup, set `allow_insecure_http: false` in `config.json`, bind to `127.0.0.1`, and use an HTTPS reverse proxy for remote access. See [the installation guide](docs/INSTALL.md) for systemd setup and [Security](docs/SECURITY.md) before choosing a remote-access mode.

To install the systemd service on the default port:

```bash
sudo scripts/install.sh
```

To use a different port:

```bash
sudo scripts/install.sh --port 9450
```

## Documentation

- [Installation and upgrades](docs/INSTALL.md)
- [CLI, web GUI, schedules, and updates](docs/USAGE.md)
- [Configuration and storage](docs/CONFIGURATION.md)
- [Security and privacy](docs/SECURITY.md)
- [Contributing and development](CONTRIBUTING.md)
- [Automated tests](test/README.md)

## Compatibility names

The application is branded **Podiatrist**. The existing `podman-mgmt` and `podman-mgmt-web` executables, the `podman_mgmt` Python package, and generated systemd unit names are retained so existing installations, schedules, and timers continue to work without migration.

## Safety

Real updates pull images and restart containers. Start with:

```bash
./podman-mgmt update --all --dry-run
```

Dry-run mode pulls images and performs checks but does not restart containers; image tags are restored afterwards. Targeted cleanup is enabled by default after real updates. It removes only superseded images of successfully updated apps and keeps images still used by any app or container; use `--no-prune` or the schedule option to disable it. See [Security](docs/SECURITY.md) before exposing the web GUI to other machines.

## License

Podiatrist is available under the [MIT License](LICENSE), copyright (c) 2026 tgoetheyn.
