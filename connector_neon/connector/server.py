"""Loopback-only HTTP server for Connector Neon (port 18735)."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from urllib.parse import urlparse

MAX_BODY_BYTES = 4 * 1024 * 1024


def make_handler(pipeline, panel_api=None):
    class NeonHandler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, format, *args):
            return

        def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
            try:
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # Browser tab closed or cancelled a keep-alive/prefetch request mid-response
                return

        def _send_json(self, status: int, payload) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self._send_bytes(status, raw, 'application/json; charset=utf-8')

        def _read_json(self):
            length = int(self.headers.get('Content-Length') or 0)
            if length > MAX_BODY_BYTES:
                raise ValueError('Request body exceeds 4 MiB limit.')
            raw = self.rfile.read(length) if length > 0 else b'{}'
            return json.loads(raw.decode('utf-8'))

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path == '/health':
                self._send_json(200, {'status': 'ok', 'service': 'connector_neon'})
                return
            if panel_api is not None and (path == '/' or path.startswith('/panel')):
                status, content_type, body = panel_api.handle_get(path, parsed.query)
                self._send_bytes(status, body, content_type)
                return
            self._send_json(404, {'error': 'not_found'})

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json()
            except ValueError as exc:
                self._send_json(400, {'error': str(exc)})
                return

            if path == '/v1/chat/completions':
                try:
                    auth = self.headers.get('Authorization', '')
                    reply = pipeline.complete(body, auth_header=auth)
                    self._send_json(200, reply)
                except Exception as exc:
                    self._send_json(500, {'error': str(exc)})
                return

            if panel_api is not None and path.startswith('/panel/api/'):
                try:
                    status, payload = panel_api.handle_post(path, body)
                    self._send_json(status, payload)
                except Exception as exc:
                    self._send_json(500, {'error': str(exc)})
                return

            self._send_json(404, {'error': 'not_found'})

    return NeonHandler


def start_server(pipeline, panel_api=None, *, host: str = '127.0.0.1', port: int = 18735) -> ThreadingHTTPServer:
    if host not in ('127.0.0.1', 'localhost'):
        raise ValueError('Connector Neon only binds to loopback (127.0.0.1 / localhost).')
    server = ThreadingHTTPServer((host, port), make_handler(pipeline, panel_api))
    server.daemon_threads = True
    return server
