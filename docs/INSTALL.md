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
chmod 600 config.json
chmod +x podman-mgmt podman-mgmt-web
```

Review `config.json`. The default compose directory is `../compose` relative to the application directory; the default Quadlet directory is `/etc/containers/systemd`. Set `compose_dir` and `quadlet_dir` to absolute paths if your layout differs.

Discover targets without changing anything:

```bash
./podman-mgmt list
```

## Install as a systemd service

Run the installer from the checkout. It preserves an existing `config.json`, creates one from `config.example.json` only when absent, and starts the web GUI on `127.0.0.1`:

```bash
sudo scripts/install.sh --port 9449
```

To use a different port:

```bash
sudo scripts/install.sh --port 9450
```

Review `config.json` and keep it private with `chmod 600 config.json` before adding secrets. A freshly created `config.json` defaults to LAN HTTP mode (`allow_insecure_http: true`); since the installed unit binds `127.0.0.1`, set `allow_insecure_http: false` if you place the service behind an HTTPS reverse proxy. Re-running the installer with a different port updates the unit and restarts an active service. The default port is 9449 when `--port` is omitted.

## Run the web GUI

```bash
./podman-mgmt-web --port 9449
```

By default the GUI binds to `0.0.0.0` in LAN HTTP mode (`allow_insecure_http: true`). Open `http://localhost:9449` — or `http://<host-ip>:9449` from another machine on the LAN. On the first visit, create the administrator account. Passwords must contain at least eight characters.

LAN HTTP mode deliberately permits unencrypted login traffic and non-`Secure` session cookies: use it only on a trusted LAN and never expose the port to the internet. For a secure setup, set `allow_insecure_http: false` in `config.json`, run `./podman-mgmt-web --host 127.0.0.1 --port 9449`, and use an HTTPS reverse proxy for remote access. In secure mode, use `localhost`, not `127.0.0.1`, for persistent local login in Chromium. See [Security](SECURITY.md) before choosing a remote-access mode.

## Manual systemd service

As an alternative to the installer, the following example assumes the application is installed in `/opt/podiatrist`. Adjust both paths and the port for your installation. It binds `127.0.0.1` for use behind an HTTPS reverse proxy (with `allow_insecure_http: false`); omit `--host 127.0.0.1` to use the default LAN HTTP mode on all interfaces.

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
