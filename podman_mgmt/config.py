"""Tool configuration, stored as JSON next to the podman-mgmt entry point."""

import json
import os

MGMT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG_PATH = os.path.join(MGMT_DIR, 'config.json')

DEFAULTS = {
    'compose_dir': os.path.normpath(os.path.join(MGMT_DIR, '..', 'compose')),
    'quadlet_dir': '/etc/containers/systemd',
    'discord_webhook': '',
    'github_token': '',
    'notify_success': False,
    'health_timeout': 60,
    'allow_insecure_http': True,
    'repos': {},
    'schedules': {},
}


class ConfigError(Exception):
    pass


class Config:
    def __init__(self, path=DEFAULT_CONFIG_PATH):
        self.path = path
        self.data = dict(DEFAULTS)
        self.load()

    def load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path) as f:
                loaded = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            raise ConfigError(f'Cannot parse {self.path}: {e}')
        if not isinstance(loaded, dict):
            raise ConfigError(f'{self.path} must contain a JSON object')
        self.data.update(loaded)

    def save(self):
        tmp = self.path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(self.data, f, indent=2)
            f.write('\n')
        # May contain the Discord webhook and GitHub token: keep it private.
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    # --- accessors (environment variables override the config file) ---

    @property
    def discord_webhook(self):
        return os.environ.get('DISCORD_WEBHOOK') or self.data.get('discord_webhook', '')

    @property
    def github_token(self):
        return os.environ.get('GITHUB_TOKEN') or self.data.get('github_token', '')

    @property
    def repos(self):
        return self.data.get('repos') or {}

    @property
    def schedules(self):
        return self.data.get('schedules') or {}

    @property
    def health_timeout(self):
        return int(self.data.get('health_timeout') or 60)

    def set_repo(self, key, value):
        self.data.setdefault('repos', {})
        if value in ('auto', ''):
            self.data['repos'].pop(key, None)
        else:
            self.data['repos'][key] = value
        self.save()
