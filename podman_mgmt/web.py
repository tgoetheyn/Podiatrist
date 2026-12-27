"""Podiatrist web GUI — HTTP server with login, REST API and SSE streaming.

Pure standard library. Serves a single-page app from webgui/ and wraps the
existing podman_mgmt modules (discovery, update, schedule, config) in a
JSON REST API. Authentication uses PBKDF2-HMAC-SHA256 password hashing with
per-user salt; credentials are stored in .webgui_auth.json (chmod 600).
Session tokens are random, kept in memory, and transmitted via HttpOnly,
SameSite=Strict, host-only cookies. LAN HTTP mode (allow_insecure_http,
enabled by default) uses plain HTTP with non-Secure cookies on trusted
LANs; set allow_insecure_http to false for Secure __Host- cookies, for
example behind an HTTPS reverse proxy.
"""

import hashlib
import hmac
import json
import mimetypes
import os
import queue
import secrets
import threading
import time
import traceback
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config as config_mod
from . import schedule as schedule_mod
from . import breaking
from . import notify
from .discovery import discover_all, load_compose_details
from .jobs import HISTORY_DAYS, JobStore, execute_update
from .util import Out

MGMT_DIR = config_mod.MGMT_DIR
WEBGUI_DIR = os.path.join(MGMT_DIR, 'webgui')
AUTH_FILE = os.path.join(MGMT_DIR, '.webgui_auth.json')
LOCK_FILE = os.path.join(MGMT_DIR, '.update.lock')

PBKDF2_ITERATIONS = 600_000
SESSION_TTL = 6 * 3600  # seconds: stay logged in for 6 hours per device
SESSION_COOKIE = '__Host-podiatrist_session'
INSECURE_SESSION_COOKIE = 'podiatrist_session'
MAX_LOGIN_ATTEMPTS = 5
LOGIN_WINDOW = 300  # seconds


def _valid_discord_webhook(webhook):
    try:
        parsed = urllib.parse.urlparse(webhook)
        host = parsed.hostname or ''
        discord_host = (host in ('discord.com', 'discordapp.com') or
                        host.endswith('.discord.com') or
                        host.endswith('.discordapp.com'))
        return (parsed.scheme == 'https' and discord_host and
                parsed.port in (None, 443) and
                parsed.path.startswith('/api/webhooks/') and
                not parsed.username and not parsed.password)
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def _hash_password(password, salt=None):
    if salt is None:
        salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt,
                                 PBKDF2_ITERATIONS)
    return salt, digest


class AuthStore:
    """Username/password store on disk. Passwords are PBKDF2-hashed."""

    def __init__(self, path=AUTH_FILE):
        self.path = path
        self.users = {}
        self.load_error = None
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path) as f:
                data = json.load(f)
            users = {}
            for username, entry in data.get('users', {}).items():
                users[username] = {
                    'salt': bytes.fromhex(entry['salt']),
                    'hash': bytes.fromhex(entry['hash']),
                }
            self.users = users
        except (json.JSONDecodeError, OSError, KeyError, ValueError) as e:
            # Fail closed: an unreadable credential store must not re-open
            # first-run setup or silently drop existing users.
            self.load_error = e

    def save(self):
        data = {'users': {u: {'salt': e['salt'].hex(), 'hash': e['hash'].hex()}
                          for u, e in self.users.items()}}
        tmp = self.path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=2)
            f.write('\n')
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def set_password(self, username, password):
        salt, digest = _hash_password(password)
        self.users[username] = {'salt': salt, 'hash': digest}
        self.save()

    def verify(self, username, password):
        entry = self.users.get(username)
        if not entry:
            # Dummy verify to equalise timing
            _hash_password(password, b'\x00' * 16)
            return False
        _, digest = _hash_password(password, entry['salt'])
        return hmac.compare_digest(digest, entry['hash'])

    def has_users(self):
        return bool(self.users)


class SessionManager:
    """In-memory session tokens with expiry."""

    def __init__(self, ttl=SESSION_TTL):
        self.ttl = ttl
        self._sessions = {}  # token -> expiry timestamp
        self._lock = threading.Lock()

    def create(self):
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[token] = time.monotonic() + self.ttl
        return token

    def valid(self, token):
        if not token:
            return False
        with self._lock:
            expiry = self._sessions.get(token)
            if expiry is None:
                return False
            if time.monotonic() >= expiry:
                del self._sessions[token]
                return False
            return True

    def destroy(self, token):
        with self._lock:
            self._sessions.pop(token, None)

    def prune(self):
        now = time.monotonic()
        with self._lock:
            expired = [t for t, e in self._sessions.items() if now >= e]
            for t in expired:
                del self._sessions[t]


class LoginRateLimiter:
    """Simple sliding-window rate limiter for login attempts per IP."""

    def __init__(self, max_attempts=MAX_LOGIN_ATTEMPTS, window=LOGIN_WINDOW):
        self.max_attempts = max_attempts
        self.window = window
        self._attempts = {}  # ip -> [timestamps]
        self._lock = threading.Lock()

    def allowed(self, ip):
        with self._lock:
            now = time.monotonic()
            attempts = [t for t in self._attempts.get(ip, [])
                        if now - t < self.window]
            self._attempts[ip] = attempts
            return len(attempts) < self.max_attempts

    def record_failure(self, ip):
        with self._lock:
            self._attempts.setdefault(ip, []).append(time.monotonic())


# ---------------------------------------------------------------------------
# SSE hub — streams update output to connected browsers
# ---------------------------------------------------------------------------

class SSEHub:
    """Fan-out hub: update output lines are pushed to all connected clients."""

    def __init__(self):
        self._clients = set()
        self._lock = threading.Lock()

    def add(self, q):
        with self._lock:
            self._clients.add(q)

    def remove(self, q):
        with self._lock:
            self._clients.discard(q)

    def broadcast(self, event, data):
        msg = f'event: {event}\ndata: {json.dumps(data)}\n\n'
        with self._lock:
            for q in list(self._clients):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    pass


class QueueOut(Out):
    """An Out that sends every line to the SSE hub as well as a buffer."""

    def __init__(self, hub, run_id):
        super().__init__(color=False)
        self.hub = hub
        self.run_id = run_id
        self.lines = []

    def line(self, text='', *styles):
        clean = text
        self.lines.append(clean)
        self.hub.broadcast('log', {'run_id': self.run_id, 'line': clean,
                                   'styles': list(styles)})


class ScheduleOut(Out):
    """Capture schedule validation errors for the JSON API."""

    def __init__(self):
        super().__init__(color=False)
        self.errors = []

    def error(self, text):
        self.errors.append(text)

    def ok(self, text):
        pass


# ---------------------------------------------------------------------------
# Update runner — executes updates in a background thread, streams via SSE
# ---------------------------------------------------------------------------

class UpdateRunner:
    """Runs recorded updates in background threads, broadcasting via SSE."""

    def __init__(self, hub, job_store=None, lock_path=LOCK_FILE):
        self.hub = hub
        self.lock_path = lock_path
        self._lock = threading.Lock()
        self._running = False
        self._run_id = None
        self.job_error = None
        self.job_store = job_store
        if self.job_store is None:
            try:
                self.job_store = JobStore()
            except Exception as e:
                self.job_error = e

    @property
    def running(self):
        with self._lock:
            return self._running

    def start(self, cfg, targets_args, want_all, dry_run, force, strict,
              no_prune, schedule_name=None):
        with self._lock:
            if self._running:
                return None
            self._running = True
            self._run_id = secrets.token_hex(8)
            run_id = self._run_id
        thread = threading.Thread(
            target=self._run, daemon=True,
            args=(cfg, targets_args, want_all, dry_run, force, strict,
                  no_prune, schedule_name, run_id))
        thread.start()
        return run_id

    def _run(self, cfg, targets_args, want_all, dry_run, force, strict,
             no_prune, schedule_name, run_id):
        hub = self.hub
        out = QueueOut(hub, run_id)
        try:
            try:
                result = execute_update(
                    cfg, out, targets_args, want_all=want_all,
                    dry_run=dry_run, force=force, strict=strict,
                    no_prune=no_prune, schedule_name=schedule_name,
                    source='web', run_id=run_id, job_store=self.job_store,
                    lock_path=self.lock_path)
            except Exception as e:
                out.error(f'Unexpected error: {e}')
                result = {'results': {}, 'ok': False, 'status': 'failed',
                          'error': str(e)}
            hub.broadcast('done', {
                'run_id': run_id,
                'results': result['results'],
                'ok': result['ok'],
                'status': result['status'],
                'error': result.get('error'),
            })
        finally:
            with self._lock:
                self._running = False
                self._run_id = None


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class WebHandler(BaseHTTPRequestHandler):
    server_version = 'Podiatrist/1.0'
    protocol_version = 'HTTP/1.1'

    # Class-level state, set by serve()
    auth_store = None
    sessions = None
    rate_limiter = None
    hub = None
    runner = None
    cfg_path = config_mod.DEFAULT_CONFIG_PATH
    allow_insecure_http = False

    # Applied to every response. style-src allows inline style attributes
    # used by the SPA markup; scripts are strictly same-origin.
    SECURITY_HEADERS = {
        'Content-Security-Policy': (
            "default-src 'self'; script-src 'self'; style-src 'self' "
            "'unsafe-inline'; img-src 'self'; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
        'X-Content-Type-Options': 'nosniff',
        'X-Frame-Options': 'DENY',
        'Referrer-Policy': 'no-referrer',
    }

    # -- helpers -----------------------------------------------------------

    def send_response(self, code, message=None):
        super().send_response(code, message)
        for name, value in self.SECURITY_HEADERS.items():
            self.send_header(name, value)

    def log_message(self, fmt, *args):
        pass  # quiet; uncomment for debugging

    def _client_ip(self):
        return self.client_address[0]

    def _send_json(self, obj, status=200, headers=None):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status, message):
        self._send_json({'error': message}, status=status)

    def _read_body(self):
        length = int(self.headers.get('Content-Length') or 0)
        if length <= 0 or length > 1_000_000:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode())
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}

    def _session_cookie_name(self):
        return (INSECURE_SESSION_COOKIE if self.allow_insecure_http
                else SESSION_COOKIE)

    def _session_token(self):
        cookie = self.headers.get('Cookie', '')
        prefix = self._session_cookie_name() + '='
        for part in cookie.split(';'):
            part = part.strip()
            if part.startswith(prefix):
                return part[len(prefix):]
        return None

    def _authenticated(self):
        return self.sessions.valid(self._session_token())

    def _require_auth(self):
        if not self._authenticated():
            self._send_error_json(401, 'authentication required')
            return False
        return True

    def _session_cookie(self, token):
        name = self._session_cookie_name()
        secure = '' if self.allow_insecure_http else 'Secure; '
        return (f'{name}={token}; {secure}Path=/; HttpOnly; '
                f'SameSite=Strict; Max-Age={SESSION_TTL}')

    def _clear_cookie(self):
        name = self._session_cookie_name()
        secure = '' if self.allow_insecure_http else 'Secure; '
        return (f'{name}=; {secure}Path=/; HttpOnly; SameSite=Strict; '
                'Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT')

    def _load_cfg(self):
        return config_mod.Config(self.cfg_path)

    # -- HTTP verbs --------------------------------------------------------

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == '/api/auth/status':
                self._send_json({'authenticated': self._authenticated(),
                                 'has_users': self.auth_store.has_users()})
            elif path == '/api/targets':
                if not self._require_auth():
                    return
                self._api_targets()
            elif path == '/api/config':
                if not self._require_auth():
                    return
                self._api_config_get()
            elif path == '/api/schedules':
                if not self._require_auth():
                    return
                self._api_schedules_get()
            elif path == '/api/jobs':
                if not self._require_auth():
                    return
                self._api_jobs()
            elif path.startswith('/api/jobs/'):
                if not self._require_auth():
                    return
                self._api_job_detail(path)
            elif path == '/api/status':
                if not self._require_auth():
                    return
                self._send_json({'update_running': self.runner.running})
            elif path == '/api/events':
                if not self._require_auth():
                    return
                self._api_sse()
            elif path == '/' or path == '/index.html':
                self._serve_static('index.html')
            elif path.startswith('/static/'):
                self._serve_static(path[len('/static/'):])
            else:
                self._send_error_json(404, 'not found')
        except Exception:
            traceback.print_exc()
            self._send_error_json(500, 'internal server error')

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == '/api/login':
                self._api_login()
            elif path == '/api/logout':
                token = self._session_token()
                if token:
                    self.sessions.destroy(token)
                self._send_json({'ok': True},
                                headers={'Set-Cookie': self._clear_cookie()})
            elif path == '/api/setup':
                self._api_setup()
            elif path == '/api/update':
                if not self._require_auth():
                    return
                self._api_update()
            elif path == '/api/config':
                if not self._require_auth():
                    return
                self._api_config_post()
            elif path == '/api/config/test-discord':
                if not self._require_auth():
                    return
                self._api_discord_test()
            elif path.startswith('/api/targets/'):
                if not self._require_auth():
                    return
                self._api_target_action(path)
            elif path == '/api/schedules':
                if not self._require_auth():
                    return
                self._api_schedule_create()
            elif path.startswith('/api/schedules/'):
                if not self._require_auth():
                    return
                self._api_schedule_action(path)
            else:
                self._send_error_json(404, 'not found')
        except Exception:
            traceback.print_exc()
            self._send_error_json(500, 'internal server error')

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path.startswith('/api/schedules/'):
                if not self._require_auth():
                    return
                name = path[len('/api/schedules/'):]
                self._api_schedule_delete(name)
            else:
                self._send_error_json(404, 'not found')
        except Exception:
            traceback.print_exc()
            self._send_error_json(500, 'internal server error')

    # -- auth endpoints ----------------------------------------------------

    def _api_login(self):
        ip = self._client_ip()
        if not self.rate_limiter.allowed(ip):
            self._send_error_json(429, 'too many failed attempts, try again later')
            return
        body = self._read_body()
        username = str(body.get('username', ''))
        password = str(body.get('password', ''))
        if self.auth_store.verify(username, password):
            token = self.sessions.create()
            self._send_json({'ok': True},
                            headers={'Set-Cookie': self._session_cookie(token)})
        else:
            self.rate_limiter.record_failure(ip)
            self._send_error_json(401, 'invalid username or password')

    def _api_setup(self):
        """First-run: create the initial admin user (only when no users exist)."""
        if self.auth_store.load_error is not None:
            self._send_error_json(
                503, 'credential store is unreadable; repair it and '
                     'restart the service')
            return
        ip = self._client_ip()
        if not self.rate_limiter.allowed(ip):
            self._send_error_json(429, 'too many attempts, try again later')
            return
        if self.auth_store.has_users():
            self._send_error_json(403, 'setup already completed')
            return
        # Throttle repeated setup attempts from the same IP.
        self.rate_limiter.record_failure(ip)
        body = self._read_body()
        username = str(body.get('username', '')).strip()
        password = str(body.get('password', ''))
        if not username or len(password) < 8:
            self._send_error_json(400, 'username required, password min 8 chars')
            return
        self.auth_store.set_password(username, password)
        token = self.sessions.create()
        self._send_json({'ok': True},
                        headers={'Set-Cookie': self._session_cookie(token)})

    # -- API: targets ------------------------------------------------------

    def _api_targets(self):
        cfg = self._load_cfg()
        targets = discover_all(cfg)
        result = []
        for t in targets:
            entry = {
                'name': t.name,
                'type': t.type,
                'path': t.path,
                'images': list(t.images),
                'containers': list(t.containers),
                'service': t.service,
                'target_repo': cfg.repos.get(t.name, ''),
            }
            if t.type == 'compose':
                entry['details_loaded'] = load_compose_details(t)
                entry['images'] = list(t.images)
                entry['containers'] = list(t.containers)
            # Repo resolution per image
            repos_info = []
            for img in entry['images']:
                repo, source = breaking.resolve_repo(img, t.name, cfg.repos)
                repos_info.append({'image': img, 'repo': repo, 'source': source})
            entry['repos'] = repos_info
            result.append(entry)
        self._send_json({'targets': result})

    def _api_target_action(self, path):
        """Save an app repository mapping or suggest one from image labels."""
        rest = path[len('/api/targets/'):]
        parts = rest.split('/')
        if len(parts) != 2 or parts[1] not in ('repo', 'fetch-repo'):
            self._send_error_json(404, 'not found')
            return
        name = urllib.parse.unquote(parts[0])
        action = parts[1]
        body = self._read_body()
        target_type = str(body.get('type') or '')
        cfg = self._load_cfg()
        matches = [t for t in discover_all(cfg)
                   if t.name == name and (not target_type or t.type == target_type)]
        if not matches:
            self._send_error_json(404, 'Podman app not found')
            return
        if len(matches) > 1:
            self._send_error_json(
                400, 'app type is required when compose and quadlet names overlap')
            return
        target = matches[0]

        if action == 'repo':
            try:
                repo = breaking.normalize_repo(body.get('repo', ''))
            except ValueError as e:
                self._send_error_json(400, str(e))
                return
            if repo and repo != 'skip':
                try:
                    metadata = breaking.github_get(
                        f'https://api.github.com/repos/{repo}', cfg.github_token)
                    if not isinstance(metadata, dict):
                        raise ValueError('unexpected GitHub response')
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        self._send_error_json(
                            404, f"GitHub repository '{repo}' was not found")
                    else:
                        self._send_error_json(
                            502, f'GitHub verification failed with HTTP {e.code}')
                    return
                except (urllib.error.URLError, ValueError, OSError) as e:
                    self._send_error_json(
                        502, f'Could not verify GitHub repository: {e}')
                    return
            cfg.set_repo(target.name, repo)
            self._send_json({'ok': True, 'repo': repo})
            return

        if target.type == 'compose' and not load_compose_details(target):
            self._send_error_json(400, 'could not read compose configuration')
            return
        detected = []
        for image in target.images:
            labels = breaking.image_labels(image)
            repo = breaking.repo_from_label(
                labels.get('org.opencontainers.image.source', ''))
            if repo:
                detected.append((image, repo))
        repos = sorted({repo for _, repo in detected})
        if not repos:
            self._send_error_json(
                404, 'no GitHub repository found in local image source labels')
            return
        if len(repos) > 1:
            self._send_error_json(
                409, 'multiple repositories found: ' + ', '.join(repos) +
                '; use the CLI for image-specific mappings')
            return
        image = next(img for img, repo in detected if repo == repos[0])
        self._send_json({'ok': True, 'repo': repos[0], 'image': image})

    # -- API: update -------------------------------------------------------

    def _api_update(self):
        body = self._read_body()
        cfg = self._load_cfg()
        targets = body.get('targets') or []
        want_all = bool(body.get('all'))
        dry_run = bool(body.get('dry_run'))
        force = bool(body.get('force'))
        strict = bool(body.get('strict'))
        no_prune = bool(body.get('no_prune'))
        schedule_name = body.get('schedule') or None

        run_id = self.runner.start(cfg, targets, want_all, dry_run, force,
                                   strict, no_prune, schedule_name)
        if run_id is None:
            self._send_error_json(409, 'an update is already running')
            return
        self._send_json({'ok': True, 'run_id': run_id})

    # -- API: job history --------------------------------------------------

    def _job_store(self):
        store = self.runner.job_store
        if store is None:
            self._send_error_json(503, 'job history database is unavailable')
        return store

    def _api_jobs(self):
        store = self._job_store()
        if store is None:
            return
        self._send_json({'days': HISTORY_DAYS,
                         'jobs': store.list_jobs(days=HISTORY_DAYS)})

    def _api_job_detail(self, path):
        store = self._job_store()
        if store is None:
            return
        raw_id = path[len('/api/jobs/'):]
        if not raw_id.isdigit():
            self._send_error_json(404, 'job not found')
            return
        job = store.get_job(int(raw_id))
        if job is None:
            self._send_error_json(404, 'job not found')
            return
        self._send_json({'job': job})

    # -- API: config -------------------------------------------------------

    def _mask(self, secret):
        if not secret:
            return ''
        if len(secret) <= 10:
            return '(set)'
        return secret[:6] + '...' + secret[-4:]

    def _api_config_get(self):
        cfg = self._load_cfg()
        self._send_json({
            'compose_dir': cfg.data.get('compose_dir'),
            'quadlet_dir': cfg.data.get('quadlet_dir'),
            'discord_webhook': self._mask(cfg.discord_webhook),
            'discord_webhook_set': bool(cfg.discord_webhook),
            'github_token': self._mask(cfg.github_token),
            'github_token_set': bool(cfg.github_token),
            'notify_success': bool(cfg.data.get('notify_success')),
            'health_timeout': cfg.health_timeout,
            'repos': dict(cfg.repos),
        })

    def _api_config_post(self):
        body = self._read_body()
        cfg = self._load_cfg()
        changed = False

        if 'discord_webhook' in body:
            cfg.data['discord_webhook'] = str(body['discord_webhook'])
            changed = True
        if 'github_token' in body:
            cfg.data['github_token'] = str(body['github_token'])
            changed = True
        if 'notify_success' in body:
            cfg.data['notify_success'] = bool(body['notify_success'])
            changed = True
        if 'health_timeout' in body:
            try:
                cfg.data['health_timeout'] = int(body['health_timeout'])
                changed = True
            except (ValueError, TypeError):
                pass
        if 'set_repo' in body:
            key = str(body['set_repo'].get('key', ''))
            value = str(body['set_repo'].get('value', ''))
            if key:
                cfg.set_repo(key, value)
                changed = True
        if 'delete_repo' in body:
            key = str(body['delete_repo'])
            cfg.data.setdefault('repos', {}).pop(key, None)
            changed = True

        if changed:
            cfg.save()
        self._send_json({'ok': True})

    def _api_discord_test(self):
        body = self._read_body()
        raw_webhook = body.get('webhook', '')
        if not isinstance(raw_webhook, str):
            self._send_error_json(400, 'webhook must be a string')
            return
        webhook = raw_webhook.strip() or self._load_cfg().discord_webhook
        if not webhook:
            self._send_error_json(400, 'no Discord webhook configured')
            return
        if not _valid_discord_webhook(webhook):
            self._send_error_json(400, 'enter a valid HTTPS Discord webhook URL')
            return
        sent = notify.send(
            webhook, 'Podiatrist test notification',
            'Your Discord webhook is configured correctly.', level='ok')
        if sent:
            self._send_json({'ok': True, 'message': 'Test message sent to Discord.'})
        else:
            self._send_error_json(
                502, 'Discord did not accept the test message; '
                'check the webhook URL and network connection')

    # -- API: schedules ----------------------------------------------------

    def _api_schedules_get(self):
        cfg = self._load_cfg()
        from .util import run
        result = []
        for name, sched in sorted(cfg.schedules.items()):
            base = f'podman-mgmt-{name}'
            enabled = run(['systemctl', 'is-enabled',
                           base + '.timer']).stdout.strip()
            active = run(['systemctl', 'is-active',
                          base + '.timer']).stdout.strip()
            result.append({
                'name': name,
                'calendar': sched.get('calendar'),
                'interval': sched.get('interval'),
                'targets': sched.get('targets', ['*']),
                'dry_run': bool(sched.get('dry_run')),
                'force': bool(sched.get('force')),
                'strict': bool(sched.get('strict')),
                'prune': bool(sched.get('prune', True)),
                'enabled': bool(sched.get('enabled')),
                'timer_enabled': enabled,
                'timer_active': active,
            })
        self._send_json({'schedules': result})

    def _api_schedule_create(self):
        body = self._read_body()
        cfg = self._load_cfg()
        out = Out(color=False)
        name = str(body.get('name', ''))
        ok = schedule_mod.create(
            cfg, out, name,
            calendar=body.get('calendar') or None,
            interval=body.get('interval') or None,
            targets=body.get('targets') or ['*'],
            dry_run=bool(body.get('dry_run')),
            force=bool(body.get('force')),
            strict=bool(body.get('strict')),
            prune=bool(body.get('prune', True)),
            enabled=not bool(body.get('disabled')),
        )
        if ok:
            self._send_json({'ok': True})
        else:
            self._send_error_json(400, 'failed to create schedule')

    def _api_schedule_action(self, path):
        # /api/schedules/<name>          -> update schedule
        # /api/schedules/<name>/<action> -> enable / disable / run
        rest = path[len('/api/schedules/'):]
        parts = rest.split('/')
        name = parts[0]
        if len(parts) == 1:
            self._api_schedule_update(name)
            return
        if len(parts) != 2:
            self._send_error_json(404, 'not found')
            return
        action = parts[1]
        cfg = self._load_cfg()
        out = Out(color=False)
        if action == 'enable':
            ok = schedule_mod.set_enabled(cfg, out, name, True)
        elif action == 'disable':
            ok = schedule_mod.set_enabled(cfg, out, name, False)
        elif action == 'run':
            run_id = self.runner.start(cfg, [], False, False, False, False,
                                       False, schedule_name=name)
            if run_id is None:
                self._send_error_json(409, 'an update is already running')
                return
            self._send_json({'ok': True, 'run_id': run_id})
            return
        else:
            self._send_error_json(404, 'not found')
            return
        if ok:
            self._send_json({'ok': True})
        else:
            self._send_error_json(400, f'failed to {action} schedule')

    def _api_schedule_update(self, name):
        """Update schedule options, name, and calendar specification."""
        body = self._read_body()
        cfg = self._load_cfg()
        if name not in cfg.schedules:
            self._send_error_json(404, 'schedule not found')
            return
        targets = None
        if 'targets' in body:
            targets = body['targets']
            if (not isinstance(targets, list) or not targets
                    or not all(isinstance(t, str) and t for t in targets)):
                self._send_error_json(
                    400, 'targets must be a non-empty list of names')
                return
        raw_name = body.get('name', name)
        new_name = raw_name.strip() if isinstance(raw_name, str) else ''
        calendar = None
        if 'calendar' in body:
            raw_calendar = body['calendar']
            calendar = (raw_calendar.strip()
                        if isinstance(raw_calendar, str) else '')
        options = {key: (bool(body[key]) if key in body else None)
                   for key in ('dry_run', 'force', 'strict', 'prune')}
        out = ScheduleOut()
        ok = schedule_mod.update(
            cfg, out, name, new_name=new_name, calendar=calendar,
            targets=targets, **options)
        if ok:
            self._send_json({'ok': True, 'name': new_name})
        else:
            self._send_error_json(
                400, '; '.join(out.errors) or 'failed to update schedule')

    def _api_schedule_delete(self, name):
        cfg = self._load_cfg()
        out = Out(color=False)
        ok = schedule_mod.delete(cfg, out, name)
        if ok:
            self._send_json({'ok': True})
        else:
            self._send_error_json(400, 'failed to delete schedule')

    # -- SSE ---------------------------------------------------------------

    def _api_sse(self):
        q = queue.Queue(maxsize=500)
        self.hub.add(q)
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Connection', 'keep-alive')
            self.send_header('X-Accel-Buffering', 'no')
            self.end_headers()
            self.wfile.write(b': connected\n\n')
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=30)
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
                except queue.Empty:
                    # Heartbeat to keep the connection alive
                    self.wfile.write(b': ping\n\n')
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.hub.remove(q)

    # -- static files ------------------------------------------------------

    def _serve_static(self, filename):
        # Prevent path traversal
        if '..' in filename or filename.startswith('/'):
            self._send_error_json(400, 'invalid path')
            return
        full = os.path.normpath(os.path.join(WEBGUI_DIR, filename))
        if not full.startswith(WEBGUI_DIR) or not os.path.isfile(full):
            self._send_error_json(404, 'not found')
            return
        ctype = mimetypes.guess_type(full)[0] or 'application/octet-stream'
        with open(full, 'rb') as f:
            body = f.read()
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(body)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def serve(port=9449, host='0.0.0.0', config_path=None):
    auth_store = AuthStore()
    sessions = SessionManager()
    rate_limiter = LoginRateLimiter()
    hub = SSEHub()
    runner = UpdateRunner(hub)

    WebHandler.auth_store = auth_store
    WebHandler.sessions = sessions
    WebHandler.rate_limiter = rate_limiter
    WebHandler.hub = hub
    WebHandler.runner = runner
    if config_path:
        WebHandler.cfg_path = config_path
    cfg = config_mod.Config(WebHandler.cfg_path)
    WebHandler.allow_insecure_http = bool(
        cfg.data.get('allow_insecure_http', True))

    # Prune expired sessions periodically
    def prune_loop():
        while True:
            time.sleep(300)
            sessions.prune()
    threading.Thread(target=prune_loop, daemon=True).start()

    server = ThreadingHTTPServer((host, port), WebHandler)
    print(f'Podiatrist listening on http://{host}:{port}')
    if WebHandler.allow_insecure_http:
        print('WARNING: allow_insecure_http is enabled; session cookies are '
              'not Secure. Use only on a trusted network.', flush=True)
    if auth_store.load_error is not None:
        print(f'WARNING: credential store {auth_store.path} is unreadable '
              f'({auth_store.load_error}); login and first-run setup are '
              'disabled until it is repaired or removed and the service is '
              'restarted.', flush=True)
    elif not auth_store.has_users():
        print('No users configured yet — open the URL and create an account.')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
