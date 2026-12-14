import http.client
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dependency_stubs import install_optional_dependency_stubs

install_optional_dependency_stubs()

import server


def handler_for(body=None):
    handler = server.AppHandler.__new__(server.AppHandler)
    handler.headers = {}
    handler.read_json = lambda: dict(body or {})
    handler.send_json = lambda value, status=200, extra_headers=None: (status, value)
    return handler


class SessionIsolationTests(unittest.TestCase):
    def test_refresh_526_keeps_session_and_does_not_repeat_token(self):
        handler = handler_for()
        handler.auth_tokens = lambda: (None, 'example-refresh')
        with patch.object(server, 'stateless_post') as post:
            response = post.return_value
            response.ok = False
            response.status_code = 526
            response.json.side_effect = ValueError()
            response.text = '<html>provider error</html>'
            status, data = handler.api_get('/api/me')
        self.assertEqual(status, 526)
        self.assertEqual(data['error'], server.AUTH_REFRESH_UNAVAILABLE_MESSAGE)
        self.assertFalse(getattr(handler, 'pending_headers', []))
        post.assert_called_once()

    def test_setup_requires_explicit_permission_and_strict_booleans(self):
        handler = handler_for()
        for result, expected in [
            ({'needs_setup': True}, False),
            ({'setup_enabled': True, 'needs_setup': 'false'}, False),
            ({'setup_enabled': True, 'needs_setup': True}, True),
        ]:
            with patch.object(server, 'edge', return_value=result):
                self.assertEqual(handler.api_get('/api/setup-status'), (200, {'needs_setup': expected}))

    def test_unavailable_admin_service_is_not_a_password_error(self):
        handler = handler_for({'action': 'setup'})
        with patch.object(server, 'stateless_post') as post:
            post.return_value.status_code = 526
            status, data = handler.api_write('POST', '/api/login')
            self.assertEqual(post.call_args.kwargs['json']['action'], 'login')
        self.assertEqual(status, 503)
        self.assertEqual(data['error'], server.SUPABASE_UNAVAILABLE_MESSAGE)

    def test_auth_cookies_do_not_leak_to_the_next_keep_alive_request(self):
        class KeepAliveProbeHandler(server.AppHandler):
            def api_get(self, path):
                if path == '/api/session-response':
                    self.pending_headers = [('Set-Cookie', 'rota_access=first-session; Path=/')]
                    return self.send_json({'ok': True})
                if path == '/api/health':
                    return self.send_json({'ok': True})
                return self.send_json({'error': 'Não encontrado'}, 404)

            def log_message(self, *_args):
                return None

        httpd = server.RotaHTTPServer(('127.0.0.1', 0), KeepAliveProbeHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=3)
        try:
            connection.request('GET', '/api/session-response')
            first = connection.getresponse()
            first.read()
            self.assertEqual(
                ['rota_access=first-session; Path=/'],
                [value for name, value in first.getheaders() if name.lower() == 'set-cookie'],
            )

            connection.request('GET', '/api/health')
            second = connection.getresponse()
            second.read()
            self.assertEqual(
                [],
                [value for name, value in second.getheaders() if name.lower() == 'set-cookie'],
            )
        finally:
            connection.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)

    def test_login_binds_auth_cookies_to_the_requesting_device(self):
        handler = handler_for({'username': 'producao', 'password': 'senha-producao'})
        handler.headers = {'X-Rota-Device-ID': 'device-production-0001'}
        response = {
            'access_token': 'access-production',
            'refresh_token': 'refresh-production',
            'user': {'id': 'production-id', 'role': 'production'},
        }

        with patch.object(server, 'edge', return_value=response):
            handler.api_write('POST', '/api/login')

        cookies = '\n'.join(value for name, value in handler.pending_headers if name == 'Set-Cookie')
        self.assertIn('rota_device=device-production-0001', cookies)

    def test_cookie_from_another_device_is_rejected_before_auth_lookup(self):
        handler = handler_for()
        handler.headers = {'X-Rota-Device-ID': 'device-production-0001'}
        handler.cookies = lambda: {
            'rota_access': 'access-driver',
            'rota_refresh': 'refresh-driver',
            'rota_device': 'device-driver-0000001',
        }

        with patch.object(server.Supa, 'rpc') as rpc:
            user = handler.current_user()

        self.assertIsNone(user)
        rpc.assert_not_called()
        cleared = '\n'.join(value for name, value in handler.pending_headers if name == 'Set-Cookie')
        self.assertIn('rota_access=;', cleared)
        self.assertIn('rota_refresh=;', cleared)
        self.assertIn('rota_device=;', cleared)

    def test_pwa_checks_the_expected_user_and_sends_device_id(self):
        source = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
        worker = (ROOT / 'static' / 'service-worker.js').read_text(encoding='utf-8')
        self.assertIn("'X-Rota-Device-ID':DEVICE_ID", source)
        self.assertIn('expectedUser !== String(user.id)', source)
        self.assertIn('rota-proxima-shell-20261214-access-v1', worker)

    def test_two_logins_keep_independent_cookie_pairs(self):
        production = handler_for({'username': 'producao', 'password': 'senha-producao'})
        driver = handler_for({'username': 'motorista', 'password': 'senha-motorista'})
        responses = [
            {
                'access_token': 'access-production',
                'refresh_token': 'refresh-production',
                'user': {'id': 'production-id', 'role': 'production'},
            },
            {
                'access_token': 'access-driver',
                'refresh_token': 'refresh-driver',
                'user': {'id': 'driver-id', 'role': 'driver'},
            },
        ]

        with patch.object(server, 'edge', side_effect=responses):
            production.api_write('POST', '/api/login')
            driver.api_write('POST', '/api/login')

        production_cookies = '\n'.join(value for name, value in production.pending_headers if name == 'Set-Cookie')
        driver_cookies = '\n'.join(value for name, value in driver.pending_headers if name == 'Set-Cookie')
        self.assertIn('access-production', production_cookies)
        self.assertIn('refresh-production', production_cookies)
        self.assertNotIn('driver', production_cookies)
        self.assertIn('access-driver', driver_cookies)
        self.assertIn('refresh-driver', driver_cookies)
        self.assertNotIn('production', driver_cookies)

    def test_six_simultaneous_devices_keep_their_own_users_and_tokens(self):
        handlers = []
        responses = []
        for index in range(6):
            handler = handler_for({'username': f'user-{index}', 'password': 'valid-password'})
            handler.headers = {'X-Rota-Device-ID': f'device-session-{index:04d}'}
            handlers.append(handler)
            responses.append({
                'access_token': f'access-session-{index}',
                'refresh_token': f'refresh-session-{index}',
                'user': {'id': f'user-id-{index}', 'role': 'production' if index else 'admin'},
            })

        with patch.object(server, 'edge', side_effect=responses):
            for handler in handlers:
                handler.api_write('POST', '/api/login')

        for index, handler in enumerate(handlers):
            cookies = '\n'.join(value for name, value in handler.pending_headers if name == 'Set-Cookie')
            self.assertIn(f'access-session-{index}', cookies)
            self.assertIn(f'refresh-session-{index}', cookies)
            self.assertIn(f'rota_device=device-session-{index:04d}', cookies)
            for other in range(6):
                if other != index:
                    self.assertNotIn(f'access-session-{other}', cookies)
                    self.assertNotIn(f'refresh-session-{other}', cookies)

    def test_logout_revokes_only_the_current_supabase_session(self):
        handler = handler_for()
        handler.auth_tokens = lambda: ('current-access-token', 'current-refresh-token')
        cleared = []
        handler.clear_auth_headers = lambda: cleared.append(True)

        with patch.object(server, 'stateless_post') as post:
            status, body = handler.api_write('POST', '/api/logout')

        self.assertEqual((200, {'ok': True}), (status, body))
        self.assertEqual([True], cleared)
        self.assertEqual(f'{server.AUTH}/logout?scope=local', post.call_args.args[0])
        self.assertEqual('Bearer current-access-token', post.call_args.kwargs['headers']['Authorization'])

    def test_edge_function_uses_a_fresh_auth_client_per_operation(self):
        source = (ROOT / 'supabase' / 'functions' / 'rota-admin' / 'index.ts').read_text(encoding='utf-8')
        self.assertNotIn('const anon = createClient', source)
        self.assertIn('const createAuthClient = () => createClient', source)
        self.assertEqual(2, source.count('createAuthClient().auth.signInWithPassword'))


if __name__ == '__main__':
    unittest.main()
