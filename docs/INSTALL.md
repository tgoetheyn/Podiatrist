# Installation

## Requirements

- Python 3.9 or newer
- Podman
- systemd
- `podman-compose` for compose stacks
- Outbound HTTPS access to GitHub for release-note checks

Podiatrist itself uses only the Python standard library, including SQLite.

## Install

```bash
git clone https://github.com/tgoetheyn/Podiatrist.git
cd Podiatrist
cp config.example.json config.json
chmod +x podman-mgmt podman-mgmt-web
```

Review `config.json`. The default compose directory is `../compose` relative to the application directory; the default Quadlet directory is `/etc/containers/systemd`. Set `compose_dir` and `quadlet_dir` to absolute paths if your layout differs.

Discover targets without changing anything:

```bash
./podman-mgmt list
```

## Run the web GUI

```bash
./podman-mgmt-web --host 127.0.0.1 --port 9449
```

Open `http://127.0.0.1:9449`. On the first visit, create the administrator account. Passwords must contain at least eight characters.

For access from another machine, use an HTTPS reverse proxy rather than exposing the built-in HTTP server directly. See [Security](SECURITY.md).

## systemd service

The following example assumes the application is installed in `/opt/podiatrist`. Adjust both paths for your installation.

Create `/etc/systemd/system/podman-mgmt-web.service`:

```ini
[Unit]
Description=Podiatrist web GUI
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/podiatrist
ExecStart=/opt/podiatrist/podman-mgmt-web --host 127.0.0.1 --port 9449
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Then run:

```bash
systemctl daemon-reload
systemctl enable --now podman-mgmt-web.service
systemctl status podman-mgmt-web.service
```

View logs with:

```bash
journalctl -u podman-mgmt-web.service -f
```

The compatibility command and unit names are intentional; see the README section "Compatibility names".

## Upgrade

```bash
cd /opt/podiatrist
git pull
systemctl restart podman-mgmt-web.service
```

`config.json`, `.webgui_auth.json`, `history.db`, and `.update.lock` are local runtime files and are not replaced by `git pull`.
