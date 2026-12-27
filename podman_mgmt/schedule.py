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


def _write_unit(path, content):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write(content)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _valid_calendar(spec):
    return run(['systemd-analyze', 'calendar', spec]).returncode == 0


def _valid_interval(spec):
    return run(['systemd-analyze', 'timespan', spec]).returncode == 0


def create(cfg, out, name, calendar=None, interval=None, targets=None,
           dry_run=False, force=False, strict=False, prune=True, enabled=True):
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
        'prune': bool(prune),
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


def update(cfg, out, name, new_name=None, calendar=None, targets=None,
           dry_run=None, force=None, strict=None, prune=None):
    """Update a schedule, including its name and calendar when supplied."""
    if name not in cfg.schedules:
        out.error(f"Schedule '{name}' does not exist")
        return False
    new_name = name if new_name is None else str(new_name).strip()
    if not NAME_RE.match(new_name):
        out.error(f"Invalid schedule name '{new_name}' (use letters, digits, - and _)")
        return False
    if new_name != name and new_name in cfg.schedules:
        out.error(f"Schedule '{new_name}' already exists")
        return False

    current = cfg.data['schedules'][name]
    updated = dict(current)
    if targets is not None:
        updated['targets'] = targets
    for key, value in (('dry_run', dry_run), ('force', force),
                       ('strict', strict), ('prune', prune)):
        if value is not None:
            updated[key] = value
    if calendar is not None:
        calendar = str(calendar).strip()
        if not current.get('calendar'):
            out.error(f"Schedule '{name}' uses an interval, not a calendar spec")
            return False
        if not calendar:
            out.error('Calendar spec cannot be empty')
            return False
        if not _valid_calendar(calendar):
            out.error(f"Invalid calendar spec '{calendar}' "
                      '(check with: systemd-analyze calendar "...")')
            return False
        updated['calendar'] = calendar

    renamed = new_name != name
    units_changed = renamed or updated.get('calendar') != current.get('calendar')
    if not units_changed:
        cfg.data['schedules'][name] = updated
        try:
            cfg.save()
        except OSError as e:
            out.error(f'Failed to save schedule: {e}')
            return False
        out.ok(f"Schedule '{name}' updated")
        return True

    if renamed:
        for path in (_service_path(new_name), _timer_path(new_name)):
            if os.path.exists(path):
                out.error(f'Systemd unit already exists: {path}')
                return False

    old_timer = _base(name) + '.timer'
    new_timer = _base(new_name) + '.timer'
    was_enabled = run(['systemctl', 'is-enabled', old_timer]).stdout.strip() == 'enabled'
    was_active = run(['systemctl', 'is-active', old_timer]).stdout.strip() == 'active'
    old_paths = (_service_path(name), _timer_path(name))
    new_paths = (_service_path(new_name), _timer_path(new_name))
    original_schedules = dict(cfg.data['schedules'])
    try:
        old_contents = {}
        for path in old_paths:
            if os.path.exists(path):
                with open(path, 'rb') as f:
                    old_contents[path] = f.read()
            else:
                old_contents[path] = None
    except OSError as e:
        out.error(f'Failed to read existing systemd units: {e}')
        return False

    def restore():
        try:
            if renamed:
                run(['systemctl', 'disable', '--now', new_timer])
                for path in new_paths:
                    if os.path.exists(path):
                        os.remove(path)
            for path, content in old_contents.items():
                if content is None:
                    if os.path.exists(path):
                        os.remove(path)
                else:
                    _write_unit(path, content.decode())
            cfg.data['schedules'] = original_schedules
            cfg.save()
            run(['systemctl', 'daemon-reload'])
            if was_enabled:
                run(['systemctl', 'enable', old_timer])
            if was_active:
                run(['systemctl', 'start' if renamed else 'restart', old_timer])
        except Exception as rollback_error:
            out.error(f'Rollback may be incomplete: {rollback_error}')

    def check(result, action):
        if result.returncode != 0:
            detail = (result.stderr or '').strip()
            raise RuntimeError(action + (': ' + detail if detail else ''))

    if renamed:
        result = run(['systemctl', 'disable', '--now', old_timer])
        if result.returncode != 0:
            out.error('Failed to disable old timer: ' + (result.stderr or '').strip())
            return False

    try:
        _write_unit(new_paths[0], _service_unit(new_name))
        _write_unit(new_paths[1], _timer_unit(new_name, updated))
        if renamed:
            for path in old_paths:
                if os.path.exists(path):
                    os.remove(path)
            del cfg.data['schedules'][name]
            cfg.data['schedules'][new_name] = updated
        else:
            cfg.data['schedules'][name] = updated
        cfg.save()
        check(run(['systemctl', 'daemon-reload']), 'Failed to reload systemd')
        if renamed:
            if was_enabled:
                check(run(['systemctl', 'enable', new_timer]),
                      'Failed to enable new timer')
            if was_active:
                check(run(['systemctl', 'start', new_timer]),
                      'Failed to start new timer')
        elif was_active:
            check(run(['systemctl', 'restart', old_timer]),
                  'Failed to restart timer')
    except Exception as e:
        restore()
        out.error(f'Failed to update schedule: {e}')
        return False

    out.ok(f"Schedule '{name}' renamed to '{new_name}'" if renamed
           else f"Schedule '{name}' updated")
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
        if not sched.get('prune', True):
            flags.append('no_prune')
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
