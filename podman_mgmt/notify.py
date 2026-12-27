"""Discord webhook notifications."""

import json
import urllib.request

COLORS = {
    'ok': 0x2ECC71,     # green
    'warn': 0xE67E22,   # orange
    'error': 0xE74C3C,  # red
}


def send(webhook, title, description='', level='ok', fields=None):
    """Send one embed message through a Discord webhook. Returns success.

    Notifications must never break an update run, so all errors are swallowed
    and reported via the return value.
    """
    if not webhook:
        return False
    embed = {
        'title': str(title)[:256],
        'description': str(description)[:4096],
        'color': COLORS.get(level, COLORS['ok']),
    }
    if fields:
        embed['fields'] = [
            {'name': str(k)[:256], 'value': str(v)[:1024], 'inline': False}
            for k, v in fields[:25]
        ]
    payload = {'embeds': [embed]}
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode(),
        headers={'Content-Type': 'application/json', 'User-Agent': 'podman-mgmt'},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status in (200, 204)
    except Exception:
        return False
