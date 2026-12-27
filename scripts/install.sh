#!/usr/bin/env bash
# Install or update the Podiatrist web service for this checkout.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/install.sh [--port PORT]

Install and start podman-mgmt-web.service for the current checkout.
The default address is http://127.0.0.1:9449. An existing config.json
is preserved; config.example.json is copied only when config.json is absent.

Options:
  --port PORT  TCP port for the web GUI (1-65535, default: 9449)
  -h, --help   Show this help

Advanced environment overrides:
  SYSTEMD_DIR  Unit directory (default: /etc/systemd/system)
  SYSTEMCTL    systemctl executable (default: systemctl)
EOF
}

PORT=9449
while [[ $# -gt 0 ]]; do
    case "$1" in
        --port)
            if [[ $# -lt 2 ]]; then
                echo '--port requires a value.' >&2
                usage >&2
                exit 2
            fi
            PORT=$2
            shift 2
            ;;
        --port=*)
            PORT=${1#*=}
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if ! [[ "$PORT" =~ ^[0-9]+$ ]]; then
    echo "Invalid port: $PORT" >&2
    exit 2
fi
PORT=$((10#$PORT))
if ((PORT < 1 || PORT > 65535)); then
    echo "Port must be between 1 and 65535: $PORT" >&2
    exit 2
fi

APP_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
SYSTEMD_DIR=${SYSTEMD_DIR:-/etc/systemd/system}
SYSTEMCTL=${SYSTEMCTL:-systemctl}
SERVICE=podman-mgmt-web.service

if [[ "$SYSTEMD_DIR" == '/etc/systemd/system' && $(id -u) -ne 0 ]]; then
    echo 'Root privileges are required to install the systemd service.' >&2
    exit 1
fi
if [[ ! -x "$APP_DIR/podman-mgmt-web" ]]; then
    echo "Web executable not found or not executable: $APP_DIR/podman-mgmt-web" >&2
    exit 1
fi
if [[ ! -f "$APP_DIR/config.example.json" ]]; then
    echo "Configuration example not found: $APP_DIR/config.example.json" >&2
    exit 1
fi

if [[ ! -f "$APP_DIR/config.json" ]]; then
    cp "$APP_DIR/config.example.json" "$APP_DIR/config.json"
    chmod 600 "$APP_DIR/config.json"
    echo "Created $APP_DIR/config.json from the example; review it before updating containers."
fi

mkdir -p "$SYSTEMD_DIR"
UNIT="$SYSTEMD_DIR/$SERVICE"
TMP="$UNIT.tmp"
cat > "$TMP" <<EOF
[Unit]
Description=Podiatrist web GUI (port $PORT)
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
WorkingDirectory="$APP_DIR"
ExecStart="$APP_DIR/podman-mgmt-web" --host 127.0.0.1 --port $PORT
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
chmod 0644 "$TMP"
mv "$TMP" "$UNIT"

"$SYSTEMCTL" daemon-reload
"$SYSTEMCTL" enable "$SERVICE"
if "$SYSTEMCTL" is-active --quiet "$SERVICE"; then
    "$SYSTEMCTL" restart "$SERVICE"
else
    "$SYSTEMCTL" start "$SERVICE"
fi

echo "Podiatrist is installed at http://127.0.0.1:$PORT"
