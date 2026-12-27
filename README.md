# Podiatrist

A self-hosted web dashboard for managing Podman container updates, with compose and Quadlet support, breaking-change detection, health checks, scheduling, Discord notifications, secure login, and SQLite job history.

**Keep your Podman containers healthy, updated, and on their feet.**

Podiatrist combines update management for `podman-compose` stacks and Quadlet containers in one Python application. It can run from the command line, through its web GUI, or automatically through systemd timers.

## Features

- Compose stack and Quadlet container discovery
- Breaking-change detection using image versions and GitHub release notes
- Health checks before and after updates
- Dry-run mode that restores image tags without restarting containers
- Scheduled updates through systemd timers
- Discord notifications for blocked or failed updates
- Modern, login-protected web interface
- SQLite history with per-target outcomes and logs for the last 30 days
- Python standard library only; no Python packages to install

## Quick start

Requirements: Python 3.9+, Podman, and systemd. Compose stacks also require `podman-compose`.

```bash
git clone https://github.com/tgoetheyn/Podiatrist.git
cd Podiatrist
cp config.example.json config.json

# Review config.json, then discover targets:
./podman-mgmt list

# Start the web GUI on localhost:
./podman-mgmt-web --host 127.0.0.1 --port 9449
```

Open `http://127.0.0.1:9449` and create the initial administrator account. See [the installation guide](docs/INSTALL.md) for systemd setup and remote-access considerations.

## Documentation

- [Installation and upgrades](docs/INSTALL.md)
- [CLI, web GUI, schedules, and updates](docs/USAGE.md)
- [Configuration and storage](docs/CONFIGURATION.md)
- [Security and privacy](docs/SECURITY.md)

## Compatibility names

The application is branded **Podiatrist**. The existing `podman-mgmt` and `podman-mgmt-web` executables, the `podman_mgmt` Python package, and generated systemd unit names are retained so existing installations, schedules, and timers continue to work without migration.

## Safety

Real updates pull images and restart containers. Start with:

```bash
./podman-mgmt update --all --dry-run
```

Dry-run mode pulls images and performs checks but does not restart containers; image tags are restored afterwards. See [Security](docs/SECURITY.md) before exposing the web GUI to other machines.
