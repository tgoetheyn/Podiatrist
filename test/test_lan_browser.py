import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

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


def non_loopback_address():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(('192.0.2.1', 9))  # Documentation address; no packet is sent.
        address = sock.getsockname()[0]
    finally:
        sock.close()
    if address.startswith('127.'):
        raise OSError('no non-loopback IPv4 address available')
    return address


def run(address):
    with tempfile.TemporaryDirectory() as tmp:
        compose_dir = os.path.join(tmp, 'compose')
        quadlet_dir = os.path.join(tmp, 'quadlet')
        os.mkdir(compose_dir)
        os.mkdir(quadlet_dir)
        config_path = os.path.join(tmp, 'config.json')
        with open(config_path, 'w') as f:
            json.dump({
                'compose_dir': compose_dir,
                'quadlet_dir': quadlet_dir,
                'allow_insecure_http': True,
                'repos': {},
                'schedules': {},
            }, f)

        class Handler(web.WebHandler):
            pass

        Handler.auth_store = web.AuthStore(os.path.join(tmp, 'auth.json'))
        Handler.sessions = web.SessionManager()
        Handler.rate_limiter = web.LoginRateLimiter()
        Handler.hub = web.SSEHub()
        Handler.runner = SimpleNamespace(running=False, job_store=None)
        Handler.cfg_path = config_path
        Handler.allow_insecure_http = True

        with patch('podman_mgmt.web.PBKDF2_ITERATIONS', 1000):
            Handler.auth_store.set_password('admin', 'test-password')
            server = QuietServer(('0.0.0.0', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'http://%s:%d' % (address, server.server_port)
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(
                        headless=True, args=['--no-sandbox', '--no-proxy-server'])
                    context = browser.new_context()
                    page = context.new_page()
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.route('**/api/events', lambda route: route.fulfill(
                        status=200, content_type='text/event-stream',
                        body=': connected\n\n'))
                    page.goto(base, wait_until='domcontentloaded')
                    page.wait_for_selector('#view-auth:not(.hidden)')
                    page.fill('#auth-username', 'admin')
                    page.fill('#auth-password', 'test-password')
                    with page.expect_response(
                            lambda response: response.url.endswith('/api/targets')
                            and response.request.method == 'GET') as targets_response:
                        page.click('#auth-submit')
                    assert targets_response.value.status == 200, targets_response.value.status
                    page.wait_for_selector('#view-main:not(.hidden)')

                    cookies = context.cookies(base)
                    session = next(c for c in cookies
                                   if c['name'] == 'podiatrist_session')
                    assert session['secure'] is False, session
                    assert session['httpOnly'] is True, session
                    assert session['sameSite'] == 'Strict', session
                    assert session['path'] == '/', session
                    remaining = session['expires'] - time.time()
                    assert 21500 < remaining <= 21650, remaining
                    assert not any(c['name'] == '__Host-podiatrist_session'
                                   for c in cookies), cookies

                    with page.expect_response(
                            lambda response: response.url.endswith('/api/targets')
                            and response.request.method == 'GET') as reload_response:
                        page.reload(wait_until='domcontentloaded')
                    assert reload_response.value.status == 200, reload_response.value.status
                    page.wait_for_selector('#view-main:not(.hidden)')

                    page.click('#btn-logout')
                    page.wait_for_selector('#view-auth:not(.hidden)')
                    assert not any(c['name'] == 'podiatrist_session'
                                   for c in context.cookies(base))
                    assert errors == [], errors
                    browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
    print('PASS Chromium non-localhost HTTP login and authenticated API request')
    print('PASS six-hour non-Secure LAN cookie survives reload and clears on logout')


@unittest.skipIf(sync_playwright is None, 'Playwright is not installed')
class LanBrowserTests(unittest.TestCase):
    def test_lan_http_browser_flow(self):
        try:
            address = non_loopback_address()
        except OSError as error:
            self.skipTest(str(error))
        run(address)


if __name__ == '__main__':
    unittest.main(verbosity=2)
