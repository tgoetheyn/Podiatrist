"""Discovery of update targets: podman-compose stacks and Quadlet units."""

import os
import re
from dataclasses import dataclass, field

from .util import run

COMPOSE_FILES = ('compose.yml', 'compose.yaml', 'docker-compose.yml',
                 'docker-compose.yaml', 'podman-compose.yml', 'podman-compose.yaml')


@dataclass
class Target:
    name: str
    type: str          # 'compose' | 'quadlet'
    path: str          # compose directory or quadlet unit file
    images: list = field(default_factory=list)
    containers: list = field(default_factory=list)  # container names for health checks
    service: str = ''  # quadlet systemd service name


def has_compose_file(directory):
    return any(os.path.isfile(os.path.join(directory, f)) for f in COMPOSE_FILES)


def find_compose_stacks(compose_dir):
    stacks = []
    if not os.path.isdir(compose_dir):
        return stacks
    for entry in sorted(os.listdir(compose_dir)):
        full = os.path.join(compose_dir, entry)
        if os.path.isdir(full) and has_compose_file(full):
            stacks.append(Target(name=entry, type='compose', path=full))
    return stacks


def find_quadlet_targets(quadlet_dir):
    targets = []
    if not os.path.isdir(quadlet_dir):
        return targets
    for entry in sorted(os.listdir(quadlet_dir)):
        if not entry.endswith('.container'):
            continue
        full = os.path.join(quadlet_dir, entry)
        if not os.path.isfile(full):
            continue
        with open(full) as f:
            text = f.read()
        service = entry[:-len('.container')]
        m = re.search(r'^ContainerName=(.*)$', text, re.MULTILINE)
        name = m.group(1).strip() if m else service
        images = [i.strip() for i in
                  re.findall(r'^Image=(.*)$', text, re.MULTILINE) if i.strip()]
        targets.append(Target(name=name, type='quadlet', path=full,
                              images=images, containers=[name], service=service))
    return targets


def discover_all(cfg):
    return (find_compose_stacks(cfg.data.get('compose_dir')) +
            find_quadlet_targets(cfg.data.get('quadlet_dir')))


def resolve_targets(cfg, names, want_all=False):
    """Map CLI target names to Target objects.

    Accepts bare names (compose stack or quadlet container), 'compose:<name>',
    'quadlet:<name>', 'compose:*', 'quadlet:*' and '*' / --all for everything.
    Returns (targets, unknown_names).
    """
    all_targets = discover_all(cfg)
    if want_all or '*' in names:
        return all_targets, []
    resolved, unknown = [], []
    for name in names:
        name = name.rstrip('/')
        if name in ('compose:*', 'quadlet:*'):
            target_type = name.split(':', 1)[0]
            match = [t for t in all_targets if t.type == target_type]
        elif name.startswith('compose:'):
            match = [t for t in all_targets
                     if t.type == 'compose' and t.name == name[len('compose:'):]]
        elif name.startswith('quadlet:'):
            match = [t for t in all_targets
                     if t.type == 'quadlet' and t.name == name[len('quadlet:'):]]
        else:
            match = [t for t in all_targets if t.name == name]
        if match:
            for t in match:
                if t not in resolved:
                    resolved.append(t)
        else:
            unknown.append(name)
    return resolved, unknown


def compose_config_values(path, key):
    """Grep a flat key (image:, container_name:) from `podman-compose config`."""
    r = run(['podman-compose', 'config'], cwd=path)
    if r.returncode != 0:
        return None
    values = []
    for line in r.stdout.splitlines():
        m = re.match(r'\s*' + re.escape(key) + r':\s*(\S+)', line)
        if m:
            values.append(m.group(1))
    return sorted(set(values))


def load_compose_details(target):
    """Fill in images and container names of a compose target. Returns success."""
    images = compose_config_values(target.path, 'image')
    if images is None:
        return False
    target.images = images
    containers = compose_config_values(target.path, 'container_name')
    if containers:
        target.containers = containers
    else:
        # Fallback: the name is the last column of the ps output
        r = run(['podman-compose', 'ps'], cwd=target.path)
        if r.returncode == 0:
            names = [line.split()[-1] for line in r.stdout.splitlines()[1:]
                     if line.split()]
            target.containers = sorted(set(names))
    return True
