import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from podman_mgmt import web


class QuietServer(web.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], ConnectionResetError):
            return
        super().handle_error(request, client_address)


def target(name, target_type):
    return {
        'name': name,
        'type': target_type,
        'path': '/tmp/' + name,
        'images': ['example/' + name + ':latest'],
        'containers': [name],
        'service': name if target_type == 'quadlet' else '',
        'target_repo': '',
        'details_loaded': True,
        'repos': [{'image': 'example/' + name + ':latest',
                   'repo': None, 'source': None}],
    }


def run():
    with tempfile.TemporaryDirectory() as tmp:
        class Handler(web.WebHandler):
            pass

        Handler.auth_store = web.AuthStore(os.path.join(tmp, 'auth.json'))
        Handler.sessions = web.SessionManager()
        Handler.rate_limiter = web.LoginRateLimiter()
        Handler.hub = web.SSEHub()
        Handler.runner = SimpleNamespace(running=False)
        Handler.cfg_path = os.path.join(tmp, 'config.json')
        with open(Handler.cfg_path, 'w') as f:
            json.dump({'repos': {}, 'schedules': {}}, f)

        with patch('podman_mgmt.web.PBKDF2_ITERATIONS', 1000):
            Handler.auth_store.set_password('admin', 'test-password')
            cert = os.path.join(tmp, 'cert.pem')
            key = os.path.join(tmp, 'key.pem')
            subprocess.run([
                'openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                '-days', '1', '-subj', '/CN=127.0.0.1',
                '-keyout', key, '-out', cert,
            ], check=True, capture_output=True)
            server = QuietServer(('127.0.0.1', 0), Handler)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'https://127.0.0.1:%d' % server.server_port
            alpha = target('alpha', 'compose')
            beta = target('beta', 'compose')
            beta['images'] = ['example/beta:latest', 'example/beta-helper:latest']
            beta['repos'] = [
                {'image': beta['images'][0], 'repo': 'owner/beta', 'source': 'config'},
                {'image': beta['images'][1], 'repo': None, 'source': None},
            ]
            gamma = target('gamma', 'quadlet')
            gamma['target_repo'] = 'skip'
            gamma['repos'] = [
                {'image': gamma['images'][0], 'repo': None, 'source': 'skip'},
            ]
            delta = target('delta', 'quadlet')
            delta['target_repo'] = 'owner/delta'
            delta['repos'] = [
                {'image': delta['images'][0], 'repo': 'owner/delta', 'source': 'config'},
            ]
            targets = [alpha, beta, gamma, delta]
            schedules = [{
                'name': 'weekly', 'calendar': 'Tue 06:00', 'interval': None,
                'targets': ['compose:*'], 'dry_run': False, 'force': False,
                'strict': False, 'prune': True, 'enabled': True,
                'timer_enabled': 'enabled', 'timer_active': 'active',
            }]
            calls = []

            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True, args=['--no-sandbox'])
                    context = browser.new_context(ignore_https_errors=True)
                    page = context.new_page()
                    page_errors = []
                    page.on('pageerror', lambda error: page_errors.append(str(error)))

                    def fulfill(route, payload, status=200, content_type='application/json'):
                        route.fulfill(status=status, content_type=content_type,
                                      body=(json.dumps(payload)
                                            if content_type == 'application/json'
                                            else payload))

                    def handle_api(route):
                        request = route.request
                        path = urlparse(request.url).path
                        if path in ('/api/auth/status', '/api/login', '/api/logout',
                                    '/api/setup'):
                            route.continue_()
                            return
                        if path == '/api/events':
                            fulfill(route, ': connected\n\n',
                                    content_type='text/event-stream')
                            return
                        body = (json.loads(request.post_data)
                                if request.post_data else None)
                        calls.append((request.method, path, body))
                        if path == '/api/targets' and request.method == 'GET':
                            fulfill(route, {'targets': targets})
                        elif path == '/api/schedules' and request.method == 'GET':
                            fulfill(route, {'schedules': schedules})
                        elif path == '/api/schedules' and request.method == 'POST':
                            created = dict(body)
                            created.update({'enabled': not body.get('disabled', False),
                                            'timer_enabled': 'disabled',
                                            'timer_active': 'inactive'})
                            schedules.append(created)
                            fulfill(route, {'ok': True})
                        elif (path.startswith('/api/schedules/')
                              and request.method == 'POST'
                              and not path.endswith(('/run', '/enable', '/disable'))):
                            name = path.rsplit('/', 1)[-1]
                            for index, sched in enumerate(schedules):
                                if sched['name'] == name:
                                    schedules[index] = dict(sched, **body)
                                    break
                            fulfill(route, {'ok': True,
                                            'name': body.get('name', name)})
                        elif path == '/api/status':
                            fulfill(route, {'update_running': False})
                        elif path == '/api/jobs':
                            fulfill(route, {'jobs': []})
                        elif path.endswith('/repo') and request.method == 'POST':
                            if body.get('repo') == 'owner/missing':
                                fulfill(route, {'error': "GitHub repository 'owner/missing' was not found"},
                                        status=404)
                            else:
                                name = path.split('/')[3]
                                repo = body.get('repo', '')
                                for item in targets:
                                    if item['name'] == name:
                                        item['target_repo'] = repo
                                        item['repos'] = [dict(
                                            entry,
                                            repo=repo if repo and repo != 'skip' else None,
                                            source=('config' if repo and repo != 'skip'
                                                    else 'skip' if repo == 'skip' else None),
                                        ) for entry in item['repos']]
                                fulfill(route, {'ok': True, 'repo': repo})
                        elif path.endswith('/fetch-repo') and request.method == 'POST':
                            fulfill(route, {'ok': True, 'repo': 'owner/detected',
                                            'image': 'example/alpha:latest'})
                        else:
                            fulfill(route, {'error': 'unexpected test request ' + path},
                                    status=500)

                    page.route('**/api/**', handle_api)
                    page.goto(base, wait_until='domcontentloaded')
                    page.wait_for_selector('#view-auth:not(.hidden)')
                    page.wait_for_function(
                        "() => { const logo = document.querySelector('.auth-logo');"
                        " return logo && logo.complete && logo.naturalWidth > 0; }")
                    assert page.locator('link[rel="icon"]').get_attribute('href') == \
                        '/static/assets/podiatrist-logo.jpg'
                    page.fill('#auth-username', 'admin')
                    page.fill('#auth-password', 'test-password')
                    page.click('#auth-submit')
                    page.wait_for_selector('#view-main:not(.hidden)')
                    page.wait_for_selector('.target-row')
                    page.wait_for_function(
                        "() => { const logo = document.querySelector('.sidebar-logo');"
                        " return logo && logo.complete && logo.naturalWidth > 0; }")
                    expected_badges = {
                        'alpha': ('missing', 'No repo mapping'),
                        'beta': ('partial', 'Partial repo mapping'),
                        'gamma': ('skipped', 'Checks skipped'),
                        'delta': ('mapped', 'Repo mapped'),
                    }
                    for name, (class_name, label) in expected_badges.items():
                        badge = page.locator(
                            '.target-row[data-name="%s"] .target-repo-status' % name)
                        assert badge.inner_text() == label
                        assert class_name in (badge.get_attribute('class') or '')

                    alpha_row = page.locator('.target-row[data-name="alpha"]')
                    beta_row = page.locator('.target-row[data-name="beta"]')
                    gamma_row = page.locator('.target-row[data-name="gamma"]')
                    alpha_row.locator('.target-row-main').click()
                    assert alpha_row.locator('.target-details').is_visible()
                    beta_row.locator('.target-row-main').click()
                    assert not alpha_row.locator('.target-details').is_visible()
                    assert beta_row.locator('.target-details').is_visible()
                    assert page.locator('#targets-list .target-row.expanded').count() == 1
                    beta_row.locator('.target-row-main').click()
                    assert not beta_row.locator('.target-details').is_visible()
                    assert page.locator('#targets-list .target-row.expanded').count() == 0
                    gamma_row.locator('.target-row-main').click()
                    with page.expect_response(
                            lambda response: response.url.endswith('/api/targets')
                            and response.request.method == 'GET'):
                        page.click('#btn-refresh-targets')
                    page.wait_for_function(
                        "() => document.querySelectorAll("
                        "'#targets-list .target-row.expanded').length === 1")
                    gamma_row = page.locator('.target-row[data-name="gamma"]')
                    assert gamma_row.locator('.target-details').is_visible()

                    cookies = context.cookies(base)
                    session = next(c for c in cookies
                                   if c['name'] == '__Host-podiatrist_session')
                    assert session['secure'] is True, session
                    assert session['httpOnly'] is True, session
                    assert session['sameSite'] == 'Strict', session
                    assert session['path'] == '/', session
                    remaining = session['expires'] - time.time()
                    assert 21500 < remaining <= 21650, remaining

                    page.reload(wait_until='domcontentloaded')
                    page.wait_for_selector('#view-main:not(.hidden)')
                    page.wait_for_selector('.target-row')

                    page.click('.nav-link[data-view="schedules"]')
                    page.wait_for_selector('#page-schedules:not(.hidden)')
                    page.click('#btn-new-schedule')
                    page.wait_for_selector('#schedule-form-card:not(.hidden)')
                    labels = [text.strip() for text in page.locator(
                        '#schedule-form-card .sched-group-options label').all_inner_texts()]
                    assert labels == ['All', 'Compose', 'Quadlet'], labels

                    page.check('#sched-group-compose')
                    compose_checked = page.locator(
                        '#sched-targets input[data-type="compose"]').evaluate_all(
                            '(boxes) => boxes.every((box) => box.checked)')
                    quadlet_checked = page.locator(
                        '#sched-targets input[data-type="quadlet"]').evaluate_all(
                            '(boxes) => boxes.every((box) => box.checked)')
                    assert compose_checked is True
                    assert quadlet_checked is False
                    page.uncheck('#sched-targets input[value="alpha"]')
                    group_state = page.locator('#sched-group-compose').evaluate(
                        '(box) => ({checked: box.checked, indeterminate: box.indeterminate})')
                    assert group_state == {'checked': False, 'indeterminate': True}, group_state
                    page.check('#sched-group-quadlet')
                    page.fill('#sched-name', 'browser-test')
                    page.fill('#sched-calendar', 'daily')
                    assert page.is_checked('#sched-prune') is True
                    page.uncheck('#sched-prune')
                    page.click('#form-schedule button[type="submit"]')
                    page.wait_for_selector('#schedule-form-card', state='hidden')
                    create = next(call for call in calls
                                  if call[0] == 'POST' and call[1] == '/api/schedules')
                    assert create[2]['targets'] == ['beta', 'quadlet:*'], create
                    assert create[2]['prune'] is False, create

                    card = page.locator('.schedule-card[data-name="weekly"]')
                    card.locator('.schedule-row-main').click()
                    panel = card.locator('.schedule-details-panel')
                    panel.wait_for(state='visible')
                    assert panel.locator('.sched-group-compose').is_checked() is True
                    assert panel.locator('.sched-opt-prune').is_checked() is True
                    panel.locator('.sched-group-quadlet').check()
                    panel.locator('input[value="alpha"]').uncheck()
                    with page.expect_response(
                            lambda response: response.url.endswith('/api/schedules/weekly')
                            and response.request.method == 'POST'):
                        panel.locator('.sched-save').click()
                    update_call = [call for call in calls
                                   if call[0] == 'POST'
                                   and call[1] == '/api/schedules/weekly'][-1]
                    assert update_call[2]['targets'] == ['beta', 'quadlet:*'], update_call
                    assert update_call[2]['prune'] is True, update_call
                    assert update_call[2]['calendar'] == 'Tue 06:00', update_call

                    page.click('.nav-link[data-view="targets"]')
                    page.wait_for_selector('#page-targets:not(.hidden)')
                    alpha = page.locator('.target-row[data-name="alpha"]')
                    alpha.locator('.target-row-main').click()
                    repo_input = alpha.locator('.target-repo-input')
                    repo_input.fill('owner/missing')
                    with page.expect_response(
                            lambda response: response.url.endswith('/api/targets/alpha/repo')
                            and response.request.method == 'POST') as missing_response:
                        alpha.locator('.target-repo-form button',
                                      has_text='Save Mapping').click()
                    assert missing_response.value.status == 404
                    save_button = alpha.locator('.target-repo-form button',
                                                has_text='Save Mapping')
                    assert save_button.is_enabled() is True
                    repo_input.fill('owner/repo')
                    with page.expect_response(
                            lambda response: response.url.endswith('/api/targets/alpha/repo')
                            and response.request.method == 'POST') as found_response:
                        alpha.locator('.target-repo-form button',
                                      has_text='Save Mapping').click()
                    assert found_response.value.status == 200
                    mapped_badge = page.locator(
                        '.target-row[data-name="alpha"] .target-repo-status.mapped')
                    mapped_badge.wait_for(state='visible')
                    assert mapped_badge.inner_text() == 'Repo mapped'

                    page.click('#btn-logout')
                    page.wait_for_selector('#view-auth:not(.hidden)')
                    remaining_cookies = [c for c in context.cookies(base)
                                         if c['name'] == '__Host-podiatrist_session']
                    assert remaining_cookies == [], remaining_cookies
                    assert page_errors == [], page_errors
                    browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
    print('PASS Chromium HTTPS login, persistent Secure cookie, reload, logout')
    print('PASS logo rendering and all repository-status badges')
    print('PASS single-open app details, closing, and refresh persistence')
    print('PASS schedule labels, bulk selection, subset/dynamic targets, prune option')
    print('PASS repository save verification success/error UI and button restoration')


@unittest.skipIf(sync_playwright is None, 'Playwright is not installed')
@unittest.skipIf(shutil.which('openssl') is None, 'openssl is required')
class BrowserTests(unittest.TestCase):
    def test_secure_browser_flow(self):
        run()


if __name__ == '__main__':
    unittest.main(verbosity=2)
