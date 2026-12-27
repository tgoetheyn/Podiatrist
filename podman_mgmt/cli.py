"""Command-line interface for Podiatrist."""

import argparse
import getpass
import os

from . import breaking
from . import config as config_mod
from . import schedule as schedule_mod
from .discovery import discover_all, load_compose_details
from .jobs import execute_update
from .util import Out


def build_parser():
    parser = argparse.ArgumentParser(
        prog='podman-mgmt',
        description='Podiatrist — manage Podman container updates (compose stacks + Quadlet).')
    parser.add_argument('--config', default=config_mod.DEFAULT_CONFIG_PATH,
                        help='path to config.json')
    parser.add_argument('--no-color', action='store_true')
    sub = parser.add_subparsers(dest='command', required=True)

    sub.add_parser('list', help='List discovered stacks and containers')

    p_reset = sub.add_parser(
        'reset-password', help='Reset a web GUI password (CLI only)')
    p_reset.add_argument('username', help='existing web GUI username')
    p_reset.add_argument(
        '--auth-file', default=os.path.join(config_mod.MGMT_DIR, '.webgui_auth.json'),
        help='credential store path (default: beside the executable)')

    p_update = sub.add_parser('update', help='Update targets')
    p_update.add_argument('targets', nargs='*',
                          help="stack/container names, 'compose:<name>', "
                               "'quadlet:<name>', 'compose:*', 'quadlet:*' or '*'")
    p_update.add_argument('--all', action='store_true', help='update all targets')
    p_update.add_argument('--dry-run', action='store_true',
                          help='pull + check, but restart nothing and restore tags')
    p_update.add_argument('--check', action='store_true',
                          help='only check for breaking changes (same as --dry-run)')
    p_update.add_argument('--force', action='store_true',
                          help='update even when breaking changes are found')
    p_update.add_argument('--strict', action='store_true',
                          help='also block when the breaking-change check '
                               'is inconclusive')
    p_update.add_argument(
        '--no-prune', action='store_true',
        help='do not remove superseded images of successfully updated apps')
    p_update.add_argument('--schedule', metavar='NAME',
                          help='use the targets/options of schedule NAME '
                               '(used by systemd timers)')

    p_config = sub.add_parser('config', help='View/edit configuration')
    config_sub = p_config.add_subparsers(dest='config_command', required=True)
    config_sub.add_parser('show', help='Show current configuration')
    p_repo = config_sub.add_parser(
        'set-repo', help='Set the GitHub repo used for breaking-change checks')
    p_repo.add_argument('key', help='target name or image name (without tag)')
    p_repo.add_argument('repo', help="'owner/repo', 'skip' or 'auto' (clear)")
    p_discord = config_sub.add_parser('set-discord',
                                      help='Set the Discord webhook URL')
    p_discord.add_argument('webhook', help='webhook URL (empty to clear)')
    p_token = config_sub.add_parser('set-token', help='Set a GitHub API token')
    p_token.add_argument('token', help='token (empty to clear)')

    p_sched = sub.add_parser('schedule', help='Manage update schedules')
    sched_sub = p_sched.add_subparsers(dest='schedule_command', required=True)
    p_create = sched_sub.add_parser('create', help='Create a schedule')
    p_create.add_argument('name')
    p_create.add_argument('--calendar',
                          help='systemd calendar spec, e.g. "Sun 04:00" or "daily"')
    p_create.add_argument('--interval',
                          help='systemd time span, e.g. 12h or 7d')
    p_create.add_argument('--targets', nargs='+', default=['*'],
                          help="targets, 'compose:*' or 'quadlet:*' (default: all)")
    p_create.add_argument('--dry-run', action='store_true',
                          help='scheduled runs only check, never restart')
    p_create.add_argument('--force', action='store_true')
    p_create.add_argument('--strict', action='store_true')
    p_create.add_argument(
        '--no-prune', action='store_true',
        help='do not remove superseded images after scheduled updates')
    p_create.add_argument('--disabled', action='store_true',
                          help='create but do not enable the timer')
    sched_sub.add_parser('list', help='List schedules and next runs')
    for cmd in ('enable', 'disable', 'delete', 'run'):
        p = sched_sub.add_parser(cmd)
        p.add_argument('name')

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    out = Out(color=False if args.no_color else None)
    if args.command == 'reset-password':
        return cmd_reset_password(out, args)
    try:
        cfg = config_mod.Config(args.config)
    except config_mod.ConfigError as e:
        out.error(str(e))
        return 1

    if args.command == 'list':
        return cmd_list(cfg, out)
    if args.command == 'update':
        return cmd_update(cfg, out, args)
    if args.command == 'config':
        return cmd_config(cfg, out, args)
    if args.command == 'schedule':
        return cmd_schedule(cfg, out, args)
    return 2


# ---------- list ----------

def cmd_list(cfg, out):
    targets = discover_all(cfg)
    if not targets:
        out.warn('No targets found')
        return 1
    for t in targets:
        out.line(f'{t.name} ({t.type})', 'bold')
        out.info(f'  path: {t.path}')
        if t.type == 'compose':
            if not load_compose_details(t):
                out.warn('  could not read compose config')
                continue
        else:
            out.info(f'  service: {t.service}')
        for img in t.images:
            repo, source = breaking.resolve_repo(img, t.name, cfg.repos)
            if source == 'skip':
                note = 'check skipped'
            elif repo:
                note = f'repo: {repo} (config)'
            else:
                note = 'repo: auto-detect from image label'
            out.info(f'  image: {img}  [{note}]')
    return 0


# ---------- update ----------

def cmd_update(cfg, out, args):
    source = ('schedule' if args.schedule and os.environ.get('INVOCATION_ID')
              else 'cli')
    result = execute_update(
        cfg, out, list(args.targets), want_all=args.all,
        dry_run=args.dry_run or args.check, check_only=args.check,
        force=args.force, strict=args.strict, no_prune=args.no_prune,
        schedule_name=args.schedule, source=source)
    return result['exit_code']


# ---------- password reset (CLI only) ----------

def cmd_reset_password(out, args):
    from .web import AuthStore

    username = args.username.strip()
    if not username:
        out.error('Username cannot be empty')
        return 1
    auth = AuthStore(args.auth_file)
    if username not in auth.users:
        out.error(f"Web GUI user '{username}' does not exist")
        return 1
    try:
        password = getpass.getpass('New password: ')
        if len(password) < 8:
            out.error('Password must contain at least 8 characters')
            return 1
        confirmation = getpass.getpass('Confirm new password: ')
    except (EOFError, KeyboardInterrupt):
        out.error('Password entry cancelled')
        return 1
    if password != confirmation:
        out.error('Passwords do not match')
        return 1
    auth.set_password(username, password)
    out.ok(f"Password updated for '{username}'. Restart podman-mgmt-web.service "
           'to invalidate existing sessions.')
    return 0


# ---------- config ----------

def _mask(secret):
    if not secret:
        return '(not set)'
    if len(secret) <= 10:
        return '(set)'
    return secret[:6] + '...' + secret[-4:]


def cmd_config(cfg, out, args):
    cmd = args.config_command
    if cmd == 'show':
        out.line('config file: ' + cfg.path, 'bold')
        for key in ('compose_dir', 'quadlet_dir', 'health_timeout',
                    'notify_success'):
            out.info(f'  {key}: {cfg.data.get(key)}')
        out.info(f'  discord_webhook: {_mask(cfg.discord_webhook)}')
        out.info(f'  github_token: {_mask(cfg.github_token)}')
        out.line('  repos:', 'bold')
        for k, v in sorted(cfg.repos.items()):
            out.info(f'    {k} -> {v}')
        if not cfg.repos:
            out.dim('    (none)')
        out.line('  schedules:', 'bold')
        for k in sorted(cfg.schedules):
            out.info(f'    {k}')
        if not cfg.schedules:
            out.dim('    (none)')
        return 0
    if cmd == 'set-repo':
        cfg.set_repo(args.key, args.repo)
        out.ok(f'repo for {args.key} set to {args.repo}')
        return 0
    if cmd == 'set-discord':
        cfg.data['discord_webhook'] = args.webhook
        cfg.save()
        out.ok('Discord webhook updated')
        return 0
    if cmd == 'set-token':
        cfg.data['github_token'] = args.token
        cfg.save()
        out.ok('GitHub token updated')
        return 0
    return 2


# ---------- schedule ----------

def cmd_schedule(cfg, out, args):
    cmd = args.schedule_command
    if cmd == 'create':
        ok = schedule_mod.create(
            cfg, out, args.name, calendar=args.calendar,
            interval=args.interval, targets=args.targets,
            dry_run=args.dry_run, force=args.force, strict=args.strict,
            prune=not args.no_prune, enabled=not args.disabled)
        return 0 if ok else 1
    if cmd == 'list':
        schedule_mod.list_schedules(cfg, out)
        return 0
    if cmd == 'enable':
        return 0 if schedule_mod.set_enabled(cfg, out, args.name, True) else 1
    if cmd == 'disable':
        return 0 if schedule_mod.set_enabled(cfg, out, args.name, False) else 1
    if cmd == 'delete':
        return 0 if schedule_mod.delete(cfg, out, args.name) else 1
    if cmd == 'run':
        return cmd_update(cfg, out, argparse.Namespace(
            targets=[], all=False, dry_run=False, check=False, force=False,
            strict=False, no_prune=False, schedule=args.name))
    return 2
