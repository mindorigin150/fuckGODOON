"""Long-lived API transport contracts: direct connections and bounded, safe retries."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import socket
import threading
import unittest
from unittest.mock import patch

from godoon.api import Client


class TransportTests(unittest.TestCase):
    """Exercise the production transport against a local server that drops responses."""

    def setUp(self):
        self.attempts = []
        self.drop_count = 1
        test = self

        class Handler(BaseHTTPRequestHandler):
            def respond(self):
                test.attempts.append(self.headers['Connection'])
                length = int(self.headers.get('Content-Length', 0))
                self.rfile.read(length)
                if len(test.attempts) <= test.drop_count:
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = respond
            do_POST = respond

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()

        def close_server():
            self.server.shutdown()
            self.server.server_close()
            thread.join(timeout=5)

        self.addCleanup(close_server)
        base = f'http://127.0.0.1:{self.server.server_port}'
        for patcher in (
            patch('godoon.api.BASE', base),
            patch.dict(os.environ, {
                'HTTP_PROXY': 'http://127.0.0.1:1', 'http_proxy': 'http://127.0.0.1:1',
                'NO_PROXY': '', 'no_proxy': '',
            }),
            patch('urllib3.util.retry.Retry.sleep'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = Client('test-session')
        self.addCleanup(self.client.close)
        # Exercise the configured HTTPS adapter on loopback HTTP without needing a TLS fixture.
        self.client.http.mount('http://', self.client.http.get_adapter('https://'))

    def test_get_recovers_from_dropped_response_with_direct_fresh_connections(self):
        self.assertEqual(self.client.request('GET', '/query', {}), {'ok': True})
        self.assertEqual(self.attempts, ['close', 'close'])

    def test_get_stops_after_three_retries(self):
        self.drop_count = 9
        with self.assertRaisesRegex(RuntimeError, '无法连接'):
            self.client.request('GET', '/query', {})
        self.assertEqual(len(self.attempts), 4)

    def test_post_with_lost_response_is_not_replayed(self):
        with self.assertRaisesRegex(RuntimeError, '无法连接'):
            self.client.request('POST', '/write', {'value': 1})
        self.assertEqual(len(self.attempts), 1)


if __name__ == '__main__':
    unittest.main()
