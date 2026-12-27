"""Health checks before and after updates."""

import json
import time

from .util import run


def container_state(name):
    """Return {'status': ..., 'health': ...} for a container, None if missing."""
    r = run(['podman', 'inspect', '--format', '{{json .State}}', name])
    if r.returncode != 0:
        return None
    try:
        state = json.loads(r.stdout)
    except json.JSONDecodeError:
        return None
    health_status = (state.get('Health') or {}).get('Status', '') or ''
    return {'status': state.get('Status', ''), 'health': health_status}


def service_state(service):
    return run(['systemctl', 'is-active', service]).stdout.strip()


def is_healthy(state):
    """Healthy = running (or active) and no healthcheck or healthcheck passing."""
    if not state:
        return False
    if state['status'] not in ('running', 'active'):
        return False
    return state['health'] in ('', 'none', 'healthy')


def snapshot(target):
    """Current health of all containers of a target: {name: state or None}.

    Quadlet targets also get a 'service:<name>' entry for the systemd service.
    """
    snap = {}
    for container in target.containers:
        snap[container] = container_state(container)
    if target.type == 'quadlet' and target.service:
        snap['service:' + target.service] = {
            'status': service_state(target.service), 'health': ''}
    return snap


def wait_healthy(target, timeout, interval=5, out=None):
    """Poll until all containers of a target are healthy or timeout expires."""
    deadline = time.monotonic() + timeout
    while True:
        snap = snapshot(target)
        if snap and all(is_healthy(s) for s in snap.values()):
            return snap
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return snap
        if out:
            out.dim(f'    waiting for containers to become healthy '
                    f'({int(remaining)}s left)')
        time.sleep(min(interval, remaining))
