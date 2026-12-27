"""Scheduled updates via systemd timers.

Each schedule gets a oneshot service + timer unit in /etc/systemd/system:
  podman-mgmt-<name>.service  -> runs `podman-mgmt update --schedule <name>`
  podman-mgmt-<name>.timer    -> triggers the service
"""

import os
import re

from .config import MGMT_DIR
from .util import run

SYSTEMD_DIR = '/etc/systemd/system'
NAME_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]*$')


def _base(name):
    return f'podman-mgmt-{name}'


def _service_path(name):
    return os.path.join(SYSTEMD_DIR, _base(name) + '.service')


def _timer_path(name):
    return os.path.join(SYSTEMD_DIR, _base(name) + '.timer')


def _service_unit(name):
    return f"""[Unit]
Description=podman-mgmt scheduled update ({name})
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
ExecStart={MGMT_DIR}/podman-mgmt update --schedule {name}
"""


def _timer_unit(name, schedule):
    lines = ['[Unit]', f'Description=podman-mgmt update timer ({name})', '',
             '[Timer]']
    if schedule.get('calendar'):
        lines.append(f"OnCalendar={schedule['calendar']}")
        lines.append('Persistent=true')
    else:
        lines.append('OnBootSec=10min')
        lines.append(f"OnUnitActiveSec={schedule['interval']}")
    lines += ['', '[Install]', 'WantedBy=timers.target', '']
    return '\n'.join(lines)


def _valid_calendar(spec):
    return run(['systemd-analyze', 'calendar', spec]).returncode == 0


def _valid_interval(spec):
    return run(['systemd-analyze', 'timespan', spec]).returncode == 0


def create(cfg, out, name, calendar=None, interval=None, targets=None,
           dry_run=False, force=False, strict=False, enabled=True):
    if not NAME_RE.match(name):
        out.error(f"Invalid schedule name '{name}' (use letters, digits, - and _)")
        return False
    if calendar and interval:
        out.error('Use either --calendar or --interval, not both')
        return False
    if calendar and not _valid_calendar(calendar):
        out.error(f"Invalid calendar spec '{calendar}' "
                  '(check with: systemd-analyze calendar "...")')
        return False
    if interval and not _valid_interval(interval):
        out.error(f"Invalid interval '{interval}' "
                  '(check with: systemd-analyze timespan ...)')
        return False
    if not calendar and not interval:
        out.error('Specify --calendar (e.g. "Sun 04:00") or --interval (e.g. 7d)')
        return False
    if name in cfg.schedules:
        out.error(f"Schedule '{name}' already exists (delete it first)")
        return False

    schedule = {
        'targets': targets or ['*'],
        'dry_run': dry_run,
        'force': force,
        'strict': strict,
        'enabled': enabled,
    }
    if calendar:
        schedule['calendar'] = calendar
    else:
        schedule['interval'] = interval

    cfg.data.setdefault('schedules', {})[name] = schedule
    cfg.save()

    with open(_service_path(name), 'w') as f:
        f.write(_service_unit(name))
    with open(_timer_path(name), 'w') as f:
        f.write(_timer_unit(name, schedule))
    run(['systemctl', 'daemon-reload'])
    if enabled:
        r = run(['systemctl', 'enable', '--now', _base(name) + '.timer'])
        if r.returncode != 0:
            out.error('Failed to enable timer: ' + r.stderr.strip())
            return False
    out.ok(f"Schedule '{name}' created" +
           (' and enabled' if enabled else ' (disabled)'))
    return True


def delete(cfg, out, name):
    if name not in cfg.schedules:
        out.error(f"Schedule '{name}' does not exist")
        return False
    run(['systemctl', 'disable', '--now', _base(name) + '.timer'])
    for path in (_service_path(name), _timer_path(name)):
        if os.path.exists(path):
            os.remove(path)
    run(['systemctl', 'daemon-reload'])
    del cfg.data['schedules'][name]
    cfg.save()
    out.ok(f"Schedule '{name}' deleted")
    return True


def set_enabled(cfg, out, name, enabled):
    if name not in cfg.schedules:
        out.error(f"Schedule '{name}' does not exist")
        return False
    action = 'enable' if enabled else 'disable'
    r = run(['systemctl', action, '--now', _base(name) + '.timer'])
    if r.returncode != 0:
        out.error(f'Failed to {action} timer: {r.stderr.strip()}')
        return False
    cfg.data['schedules'][name]['enabled'] = enabled
    cfg.save()
    out.ok(f"Schedule '{name}' {'enabled' if enabled else 'disabled'}")
    return True


def list_schedules(cfg, out):
    schedules = cfg.schedules
    if not schedules:
        out.info('No schedules configured. Create one with:')
        out.info('  podman-mgmt schedule create weekly --calendar "Sun 04:00"')
        return
    for name, sched in sorted(schedules.items()):
        out.line('')
        out.line(name, 'bold')
        when = (f"calendar: {sched['calendar']}" if sched.get('calendar')
                else f"every {sched['interval']}")
        out.info(f'  when:     {when}')
        out.info(f'  targets:  {", ".join(sched.get("targets", ["*"]))}')
        flags = [flag for flag in ('dry_run', 'force', 'strict') if sched.get(flag)]
        out.info(f'  options:  {", ".join(flags) or "none"}')
        enabled = run(['systemctl', 'is-enabled',
                       _base(name) + '.timer']).stdout.strip()
        active = run(['systemctl', 'is-active',
                      _base(name) + '.timer']).stdout.strip()
        out.info(f'  timer:    {enabled}/{active}')
    out.line('')
    r = run(['systemctl', 'list-timers', '--all', 'podman-mgmt-*', '--no-pager'])
    if r.returncode == 0 and r.stdout.strip():
        out.info('Next runs:')
        out.dim(r.stdout.rstrip())
