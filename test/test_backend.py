import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from podman_mgmt import cli, jobs, schedule, update, web
from podman_mgmt.config import Config
from podman_mgmt.discovery import Target
from podman_mgmt.update import RESULT_FAILED, RESULT_OK, Updater


class FakeOut:
    color = False

    def __init__(self, *args, **kwargs):
        self.messages = []

    def line(self, text='', *styles):
        self.messages.append(str(text))

    def info(self, text):
        self.line(text)

    def dim(self, text):
        self.line(text)

    def ok(self, text):
        self.line(text)

    def warn(self, text):
        self.line(text)

    def error(self, text):
        self.line(text)

    def header(self, text):
        self.line(text)


def result(cmd, returncode=0, stdout='', stderr=''):
    return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)


def write_config(path, data=None):
    contents = {'repos': {}, 'schedules': {}}
    contents.update(data or {})
    with open(path, 'w') as f:
        json.dump(contents, f)


class ServeConfigTests(unittest.TestCase):
    def test_serve_reads_explicit_lan_http_opt_in(self):
        class FakeAuthStore:
            def __init__(self):
                self.load_error = None

            def has_users(self):
                return True

        class FakeRunner:
            def __init__(self, hub):
                pass

        class FakeServer:
            instances = []

            def __init__(self, address, handler):
                self.address = address
                self.handler = handler
                self.served = False
                self.closed = False
                self.instances.append(self)

            def serve_forever(self):
                self.served = True

            def server_close(self):
                self.closed = True

        class FakeThread:
            def __init__(self, target=None, daemon=None):
                self.target = target

            def start(self):
                pass

        names = ('auth_store', 'sessions', 'rate_limiter', 'hub', 'runner',
                 'cfg_path', 'allow_insecure_http')
        saved = {name: getattr(web.WebHandler, name) for name in names}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                config_path = os.path.join(tmp, 'config.json')
                write_config(config_path, {'allow_insecure_http': True})
                with patch('podman_mgmt.web.AuthStore', FakeAuthStore), \
                     patch('podman_mgmt.web.UpdateRunner', FakeRunner), \
                     patch('podman_mgmt.web.ThreadingHTTPServer', FakeServer), \
                     patch('podman_mgmt.web.threading.Thread', FakeThread), \
                     patch('builtins.print'):
                    web.serve(host='127.0.0.1', config_path=config_path)
                    self.assertTrue(web.WebHandler.allow_insecure_http)
                    write_config(config_path, {'allow_insecure_http': False})
                    web.serve(host='127.0.0.1', config_path=config_path)
                    self.assertFalse(web.WebHandler.allow_insecure_http)
                self.assertTrue(FakeServer.instances[-1].served)
                self.assertTrue(FakeServer.instances[-1].closed)
        finally:
            for name, value in saved.items():
                setattr(web.WebHandler, name, value)


class SessionTests(unittest.TestCase):
    def test_cookie_attributes_and_logout_expiry(self):
        handler = object.__new__(web.WebHandler)
        cookie = handler._session_cookie('secret-token')
        self.assertTrue(cookie.startswith('__Host-podiatrist_session=secret-token;'))
        for attribute in ('Secure', 'Path=/', 'HttpOnly', 'SameSite=Strict',
                          'Max-Age=21600'):
            self.assertIn(attribute, cookie)
        self.assertNotIn('Domain=', cookie)
        cleared = handler._clear_cookie()
        self.assertIn('Max-Age=0', cleared)
        self.assertIn('Expires=Thu, 01 Jan 1970 00:00:00 GMT', cleared)
        self.assertIn('Secure', cleared)
        self.assertIn('HttpOnly', cleared)
        self.assertIn('SameSite=Strict', cleared)

    def test_explicit_lan_http_cookie_mode(self):
        handler = object.__new__(web.WebHandler)
        handler.allow_insecure_http = True
        cookie = handler._session_cookie('lan-token')
        self.assertTrue(cookie.startswith('podiatrist_session=lan-token;'))
        self.assertNotIn('Secure', cookie)
        self.assertNotIn('__Host-', cookie)
        for attribute in ('Path=/', 'HttpOnly', 'SameSite=Strict',
                          'Max-Age=21600'):
            self.assertIn(attribute, cookie)
        cleared = handler._clear_cookie()
        self.assertTrue(cleared.startswith('podiatrist_session=;'))
        self.assertNotIn('Secure', cleared)
        self.assertIn('Max-Age=0', cleared)
        handler.headers = {
            'Cookie': '__Host-podiatrist_session=secure; podiatrist_session=lan'
        }
        self.assertEqual(handler._session_token(), 'lan')
        handler.headers = {'Cookie': '__Host-podiatrist_session=secure'}
        self.assertIsNone(handler._session_token())

    def test_server_side_session_expires_after_six_hours(self):
        now = [1000.0]
        with patch('podman_mgmt.web.time.monotonic', side_effect=lambda: now[0]):
            sessions = web.SessionManager()
            token = sessions.create()
            now[0] += 6 * 3600 - 1
            self.assertTrue(sessions.valid(token))
            now[0] += 1
            self.assertFalse(sessions.valid(token))

    def test_only_host_cookie_name_is_read(self):
        handler = object.__new__(web.WebHandler)
        handler.headers = {
            'Cookie': 'podman_mgmt_session=old; __Host-podiatrist_session=new'
        }
        self.assertEqual(handler._session_token(), 'new')
        handler.headers = {'Cookie': 'podman_mgmt_session=old'}
        self.assertIsNone(handler._session_token())


class HttpAuthTests(unittest.TestCase):
    def test_login_status_and_logout_over_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            class Handler(web.WebHandler):
                pass

            Handler.auth_store = web.AuthStore(os.path.join(tmp, 'auth.json'))
            Handler.sessions = web.SessionManager()
            Handler.rate_limiter = web.LoginRateLimiter()
            Handler.hub = web.SSEHub()
            Handler.runner = SimpleNamespace(running=False)
            Handler.cfg_path = os.path.join(tmp, 'config.json')
            with patch('podman_mgmt.web.PBKDF2_ITERATIONS', 1000):
                Handler.auth_store.set_password('admin', 'test-password')
                server = web.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                def request(method, path, body=None, headers=None):
                    conn = http.client.HTTPConnection(
                        '127.0.0.1', server.server_port, timeout=5)
                    try:
                        conn.request(method, path, body=body, headers=headers or {})
                        response = conn.getresponse()
                        data = response.read()
                        return (response.status, data,
                                response.getheader('Set-Cookie'))
                    finally:
                        conn.close()

                try:
                    body = json.dumps({'username': 'admin',
                                       'password': 'test-password'})
                    status_code, _, cookie = request(
                        'POST', '/api/login', body=body,
                        headers={'Content-Type': 'application/json'})
                    self.assertEqual(status_code, 200)
                    self.assertIn('Max-Age=21600', cookie)
                    pair = cookie.split(';', 1)[0]

                    status_code, data, _ = request(
                        'GET', '/api/auth/status', headers={'Cookie': pair})
                    self.assertEqual(status_code, 200)
                    self.assertTrue(json.loads(data)['authenticated'])

                    old_pair = pair.replace('__Host-podiatrist_session',
                                            'podman_mgmt_session')
                    status_code, data, _ = request(
                        'GET', '/api/auth/status', headers={'Cookie': old_pair})
                    self.assertEqual(status_code, 200)
                    self.assertFalse(json.loads(data)['authenticated'])

                    status_code, _, cookie = request(
                        'POST', '/api/logout', body='{}',
                        headers={'Cookie': pair,
                                 'Content-Type': 'application/json'})
                    self.assertEqual(status_code, 200)
                    self.assertIn('Max-Age=0', cookie)

                    status_code, data, _ = request(
                        'GET', '/api/auth/status', headers={'Cookie': pair})
                    self.assertEqual(status_code, 200)
                    self.assertFalse(json.loads(data)['authenticated'])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)


class RepositoryVerificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config_path = os.path.join(self.tmp.name, 'config.json')
        write_config(self.config_path)
        self.cfg = Config(self.config_path)
        self.target = Target(name='app', type='quadlet', path='/tmp/app.container',
                             images=['example/app:latest'], containers=['app'],
                             service='app')

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, repo, github_result=None, github_error=None):
        handler = object.__new__(web.WebHandler)
        handler._read_body = lambda: {'type': 'quadlet', 'repo': repo}
        handler._load_cfg = lambda: self.cfg
        handler.responses = []
        handler._send_json = lambda obj, status=200, headers=None: \
            handler.responses.append((status, obj))
        handler._send_error_json = lambda status, message: \
            handler.responses.append((status, {'error': message}))
        github = Mock()
        if github_error is not None:
            github.side_effect = github_error
        else:
            github.return_value = github_result or {'full_name': repo}
        with patch('podman_mgmt.web.discover_all', return_value=[self.target]), \
             patch('podman_mgmt.web.breaking.github_get', github):
            handler._api_target_action('/api/targets/app/repo')
        return handler.responses, github

    def test_existing_repository_is_verified_and_saved(self):
        responses, github = self.call('owner/repo', {'full_name': 'owner/repo'})
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(self.cfg.repos['app'], 'owner/repo')
        github.assert_called_once_with('https://api.github.com/repos/owner/repo', '')
        self.assertEqual(Config(self.config_path).repos['app'], 'owner/repo')

    def test_missing_repository_is_not_saved(self):
        error = urllib.error.HTTPError('https://api.github.com/repos/owner/missing',
                                       404, 'not found', None, None)
        responses, _ = self.call('owner/missing', github_error=error)
        self.assertEqual(responses[0][0], 404)
        self.assertNotIn('app', self.cfg.repos)
        self.assertNotIn('app', Config(self.config_path).repos)

    def test_network_failure_is_not_saved(self):
        responses, _ = self.call('owner/repo',
                                 github_error=urllib.error.URLError('offline'))
        self.assertEqual(responses[0][0], 502)
        self.assertNotIn('app', self.cfg.repos)

    def test_skip_and_empty_bypass_verification(self):
        responses, github = self.call('skip')
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(self.cfg.repos['app'], 'skip')
        github.assert_not_called()
        responses, github = self.call('')
        self.assertEqual(responses[0][0], 200)
        self.assertNotIn('app', self.cfg.repos)
        github.assert_not_called()


class CleanupTests(unittest.TestCase):
    def make_updater(self, prune=True, dry_run=False):
        cfg = SimpleNamespace(data={'notify_success': False})
        out = FakeOut()
        updater = Updater(cfg, out, prune=prune, dry_run=dry_run)
        self.app = Target(name='app', type='quadlet', path='/tmp/app.container',
                          images=['app:latest'], containers=['app'], service='app')
        self.failed = Target(name='failed', type='quadlet',
                             path='/tmp/failed.container', images=['failed:latest'],
                             containers=['failed'], service='failed')
        self.other = Target(name='other', type='quadlet',
                            path='/tmp/other.container', images=['other:latest'],
                            containers=['other'], service='other')
        previous = {
            'app': {'old-remove', 'old-used', 'old-current-other', 'new-id'},
            'failed': {'old-failed'},
        }

        def fake_update(target):
            updater._previous_image_ids[target.name] = previous[target.name]
            return RESULT_OK if target.name == 'app' else RESULT_FAILED

        updater.update_target = fake_update
        return updater

    def test_only_unreferenced_superseded_image_is_removed(self):
        updater = self.make_updater()
        ids = {'app:latest': 'new-id', 'failed:latest': 'failed-new',
               'other:latest': 'old-current-other'}
        commands = []

        def fake_run(cmd, **kwargs):
            commands.append(cmd)
            if cmd[:3] == ['podman', 'ps', '-aq']:
                ancestor = cmd[-1].split('=', 1)[1]
                return result(cmd, stdout='container-id\n'
                              if ancestor == 'old-used' else '')
            return result(cmd)

        with patch('podman_mgmt.update.breaking.image_id',
                   side_effect=lambda image: ids.get(image, '')), \
             patch('podman_mgmt.update.discover_all',
                   return_value=[self.app, self.failed, self.other]), \
             patch('podman_mgmt.update.run', side_effect=fake_run):
            results = updater.update_all([self.app, self.failed])
        self.assertEqual(results, {'app': RESULT_OK, 'failed': RESULT_FAILED})
        removals = [cmd for cmd in commands if cmd[:3] == ['podman', 'image', 'rm']]
        self.assertEqual(removals, [['podman', 'image', 'rm', 'old-remove']])
        self.assertFalse(any('prune' in cmd for cmd in commands))
        checked = {cmd[-1].split('=', 1)[1] for cmd in commands
                   if cmd[:3] == ['podman', 'ps', '-aq']}
        self.assertEqual(checked, {'old-remove', 'old-used'})

    def test_disabled_or_dry_run_cleanup_does_nothing(self):
        for prune, dry_run in ((False, False), (True, True)):
            with self.subTest(prune=prune, dry_run=dry_run):
                updater = self.make_updater(prune=prune, dry_run=dry_run)
                with patch('podman_mgmt.update.breaking.image_id') as image_id, \
                     patch('podman_mgmt.update.run') as run_mock:
                    updater.update_all([self.app])
                image_id.assert_not_called()
                run_mock.assert_not_called()

    def test_unknown_current_image_aborts_cleanup(self):
        updater = self.make_updater()
        ids = {'app:latest': 'new-id', 'failed:latest': 'failed-new',
               'other:latest': ''}
        with patch('podman_mgmt.update.breaking.image_id',
                   side_effect=lambda image: ids.get(image, '')), \
             patch('podman_mgmt.update.discover_all',
                   return_value=[self.app, self.failed, self.other]), \
             patch('podman_mgmt.update.run') as run_mock:
            updater.update_all([self.app])
        run_mock.assert_not_called()


class ScheduleTests(unittest.TestCase):
    def test_create_rename_calendar_and_prune_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = os.path.join(tmp, 'config.json')
            write_config(config_path)
            cfg = Config(config_path)
            out = FakeOut()

            def fake_run(cmd, **kwargs):
                if cmd[:2] == ['systemctl', 'is-enabled']:
                    return result(cmd, stdout='disabled\n')
                if cmd[:2] == ['systemctl', 'is-active']:
                    return result(cmd, stdout='inactive\n')
                return result(cmd)

            with patch('podman_mgmt.schedule.SYSTEMD_DIR', tmp), \
                 patch('podman_mgmt.schedule.run', side_effect=fake_run):
                self.assertTrue(schedule.create(
                    cfg, out, 'weekly', calendar='Tue 06:00',
                    targets=['compose:*'], prune=False, enabled=False))
                self.assertFalse(cfg.schedules['weekly']['prune'])
                self.assertTrue(os.path.exists(os.path.join(
                    tmp, 'podman-mgmt-weekly.timer')))
                self.assertTrue(schedule.update(cfg, out, 'weekly', prune=True))
                self.assertTrue(cfg.schedules['weekly']['prune'])
                self.assertTrue(schedule.update(
                    cfg, out, 'weekly', new_name='renamed', calendar='daily',
                    prune=False))
            self.assertNotIn('weekly', cfg.schedules)
            self.assertEqual(cfg.schedules['renamed']['calendar'], 'daily')
            self.assertFalse(cfg.schedules['renamed']['prune'])
            self.assertFalse(os.path.exists(os.path.join(
                tmp, 'podman-mgmt-weekly.timer')))
            self.assertTrue(os.path.exists(os.path.join(
                tmp, 'podman-mgmt-renamed.timer')))
            saved = Config(config_path).schedules['renamed']
            self.assertEqual(saved['calendar'], 'daily')
            self.assertFalse(saved['prune'])

    def test_web_schedule_api_propagates_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = os.path.join(tmp, 'config.json')
            write_config(config_path)
            cfg = Config(config_path)

            def handler(body):
                instance = object.__new__(web.WebHandler)
                instance._read_body = lambda: body
                instance._load_cfg = lambda: cfg
                instance.responses = []
                instance._send_json = lambda obj, status=200, headers=None: \
                    instance.responses.append((status, obj))
                instance._send_error_json = lambda status, message: \
                    instance.responses.append((status, {'error': message}))
                return instance

            create_handler = handler({
                'name': 'api-weekly', 'calendar': 'daily',
                'targets': ['compose:*'], 'prune': False, 'disabled': True,
            })
            with patch('podman_mgmt.schedule.SYSTEMD_DIR', tmp), \
                 patch('podman_mgmt.schedule.run',
                       return_value=result(['systemctl'])), \
                 patch('podman_mgmt.web.Out', FakeOut):
                create_handler._api_schedule_create()
            self.assertEqual(create_handler.responses[0][0], 200)
            self.assertFalse(cfg.schedules['api-weekly']['prune'])

            get_handler = handler(None)
            with patch('podman_mgmt.util.run',
                       return_value=result(['systemctl'], stdout='disabled\n')):
                get_handler._api_schedules_get()
            self.assertFalse(get_handler.responses[0][1]['schedules'][0]['prune'])

            update_handler = handler({
                'name': 'api-weekly', 'targets': ['quadlet:*'],
                'dry_run': False, 'force': False, 'strict': False,
                'prune': True,
            })
            update_handler._api_schedule_update('api-weekly')
            self.assertEqual(update_handler.responses[0][0], 200)
            self.assertTrue(cfg.schedules['api-weekly']['prune'])
            self.assertEqual(cfg.schedules['api-weekly']['targets'], ['quadlet:*'])
            self.assertTrue(Config(config_path).schedules['api-weekly']['prune'])

    def test_cli_no_prune_options_parse(self):
        parser = cli.build_parser()
        args = parser.parse_args(['update', '--all', '--no-prune'])
        self.assertTrue(args.no_prune)
        args = parser.parse_args(['schedule', 'create', 'weekly',
                                  '--calendar', 'daily', '--no-prune'])
        self.assertTrue(args.no_prune)


class ScheduleExecutionTests(unittest.TestCase):
    def test_schedule_prune_and_cli_override_reach_updater_and_history(self):
        cases = [
            ({'targets': ['*'], 'prune': False}, False, False),
            ({'targets': ['*'], 'prune': True}, False, True),
            ({'targets': ['*'], 'prune': True}, True, False),
            ({'targets': ['*']}, False, True),
        ]
        captured = []

        class FakeUpdater:
            def __init__(self, cfg, out, **kwargs):
                captured.append(kwargs['prune'])

            def update_all(self, targets):
                return {target.name: RESULT_OK for target in targets}

        target = Target(name='app', type='quadlet', path='/tmp/app.container',
                        images=['app:latest'], containers=['app'], service='app')
        with tempfile.TemporaryDirectory() as tmp:
            store = jobs.JobStore(os.path.join(tmp, 'history.db'))
            for index, (sched, no_prune, expected) in enumerate(cases):
                with self.subTest(sched=sched, no_prune=no_prune):
                    cfg = SimpleNamespace(schedules={'weekly': sched})
                    with patch('podman_mgmt.jobs.Updater', FakeUpdater), \
                         patch('podman_mgmt.jobs.resolve_targets',
                               return_value=([target], [])):
                        run_id = 'run-%d' % index
                        execution = jobs.execute_update(
                            cfg, FakeOut(), [], schedule_name='weekly',
                            no_prune=no_prune, job_store=store,
                            lock_path=os.path.join(tmp, 'update.lock'),
                            run_id=run_id)
                    self.assertEqual(execution['exit_code'], 0)
                    self.assertEqual(captured[-1], expected)
                    recorded = next(job for job in store.list_jobs()
                                    if job['run_id'] == run_id)
                    self.assertEqual(recorded['prune'], expected)


class SecurityUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_serve_defaults_to_all_interfaces(self):
        import inspect
        sig = inspect.signature(web.serve)
        self.assertEqual(sig.parameters['host'].default, '0.0.0.0')

    def test_lan_http_mode_is_the_config_default(self):
        path = os.path.join(self.tmp.name, 'missing.json')
        self.assertTrue(Config(path).data['allow_insecure_http'])

    def test_config_save_restricts_permissions(self):
        path = os.path.join(self.tmp.name, 'config.json')
        with open(path, 'w') as f:
            f.write('{}')
        os.chmod(path, 0o644)
        cfg = Config(path)
        cfg.data['github_token'] = 'secret-token'
        cfg.save()
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(Config(path).data['github_token'], 'secret-token')

    def test_auth_store_fails_closed_on_corrupt_file(self):
        path = os.path.join(self.tmp.name, 'auth.json')
        with open(path, 'w') as f:
            f.write('{not json')
        store = web.AuthStore(path)
        self.assertIsNotNone(store.load_error)
        self.assertEqual(store.users, {})
        self.assertFalse(store.has_users())

    def test_auth_store_loads_valid_file_without_error(self):
        path = os.path.join(self.tmp.name, 'auth.json')
        with patch('podman_mgmt.web.PBKDF2_ITERATIONS', 1000):
            store = web.AuthStore(path)
            store.set_password('admin', 'test-password')
            reloaded = web.AuthStore(path)
            self.assertIsNone(reloaded.load_error)
            self.assertTrue(reloaded.has_users())
            self.assertTrue(reloaded.verify('admin', 'test-password'))
            self.assertFalse(reloaded.verify('admin', 'wrong-password'))


class SecurityHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.auth_path = os.path.join(self.tmp.name, 'auth.json')
        self.config_path = os.path.join(self.tmp.name, 'config.json')
        write_config(self.config_path)

        # Fresh handler subclass per test so class-level state is isolated.
        self.Handler = type('Handler', (web.WebHandler,), {})
        self.Handler.auth_store = web.AuthStore(self.auth_path)
        self.Handler.sessions = web.SessionManager()
        self.Handler.rate_limiter = web.LoginRateLimiter()
        self.Handler.hub = web.SSEHub()
        self.Handler.runner = SimpleNamespace(running=False)
        self.Handler.cfg_path = self.config_path
        self.Handler.allow_insecure_http = False
        iterations = patch('podman_mgmt.web.PBKDF2_ITERATIONS', 1000)
        iterations.start()
        self.addCleanup(iterations.stop)
        self.server = web.ThreadingHTTPServer(('127.0.0.1', 0), self.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(
            '127.0.0.1', self.server.server_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            data = response.read()
            header_dict = {k.lower(): v for k, v in response.getheaders()}
            return response.status, header_dict, data
        finally:
            conn.close()

    def post_json(self, path, payload):
        return self.request('POST', path, body=json.dumps(payload),
                            headers={'Content-Type': 'application/json'})

    def test_security_headers_on_api_and_static_responses(self):
        for path in ('/api/auth/status', '/', '/static/app.js'):
            with self.subTest(path=path):
                status, headers, _ = self.request('GET', path)
                self.assertEqual(status, 200)
                self.assertIn('content-security-policy', headers)
                self.assertIn("script-src 'self'",
                              headers['content-security-policy'])
                self.assertIn('frame-ancestors',
                              headers['content-security-policy'])
                self.assertEqual(headers.get('x-content-type-options'),
                                 'nosniff')
                self.assertEqual(headers.get('x-frame-options'), 'DENY')
                self.assertEqual(headers.get('referrer-policy'), 'no-referrer')

    def test_setup_creates_first_user_then_refuses(self):
        status, headers, _ = self.post_json(
            '/api/setup', {'username': 'admin', 'password': 'test-password'})
        self.assertEqual(status, 200)
        self.assertIn('__Host-podiatrist_session=', headers.get('set-cookie', ''))
        status, _, data = self.post_json(
            '/api/setup', {'username': 'other', 'password': 'test-password'})
        self.assertEqual(status, 403)
        self.assertIn('error', json.loads(data))

    def test_setup_refused_when_credential_store_unreadable(self):
        with open(self.auth_path, 'w') as f:
            f.write('{corrupt')
        self.Handler.auth_store = web.AuthStore(self.auth_path)
        status, _, data = self.post_json(
            '/api/setup', {'username': 'admin', 'password': 'test-password'})
        self.assertEqual(status, 503)
        self.assertIn('unreadable', json.loads(data)['error'])
        self.assertFalse(self.Handler.auth_store.has_users())

    def test_setup_is_rate_limited_per_ip(self):
        statuses = [self.post_json('/api/setup', {})[0] for _ in range(6)]
        self.assertEqual(statuses, [400, 400, 400, 400, 400, 429])
        self.assertFalse(self.Handler.auth_store.has_users())

    def test_internal_error_response_is_generic(self):
        broken = Mock()
        broken.has_users.side_effect = RuntimeError('s3cret /private/path')
        self.Handler.auth_store = broken
        with patch('podman_mgmt.web.traceback.print_exc'):
            status, _, data = self.request('GET', '/api/auth/status')
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(data), {'error': 'internal server error'})
        self.assertNotIn(b's3cret', data)
        self.assertNotIn(b'/private/path', data)


if __name__ == '__main__':
    unittest.main(verbosity=2)
