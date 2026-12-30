"""Loopback view for an already-open Codex chat. Stops after inactivity."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from time import monotonic
from threading import Lock
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lens import METER, PANEL

PORT = 43861
HOST = f'127.0.0.1:{PORT}'
LOCK = Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if (self.headers.get('Host') != HOST or self.headers.get('Sec-Fetch-Site') == 'cross-site'
                and self.headers.get('Sec-Fetch-Mode') != 'navigate'):
            return self.send_error(403)
        parts = urlsplit(self.path)
        if parts.path == '/':
            content, mime = PANEL.encode('utf-8'), 'text/html'
        elif parts.path == '/usage' and self.headers.get('X-Token-Lens') == '1':
            selected = parse_qs(parts.query).get('chat',[''])[0]
            with LOCK:
                qs = parse_qs(parts.query)
                source = qs.get('source',['auto'])[0]
                if source not in ('auto','local','api','api_local','cc','account'):
                    return self.send_error(400)
                force = qs.get('force',['0'])[0] == '1'
                content = json.dumps(METER.snapshot(selected,source,force)).encode('utf-8')
            mime = 'application/json'
        elif parts.path == '/update' and self.headers.get('X-Token-Lens') == '1':
            action = parse_qs(parts.query).get('action', [''])[0]
            if action not in ('check', 'dismiss'):
                return self.send_error(400)
            with LOCK:
                content = json.dumps(METER.updater.handle(action)).encode('utf-8')
            mime = 'application/json'
        else:
            return self.send_error(404)
        self.server.activity = monotonic()
        self.send_response(200)
        self.send_header('Content-Type', mime+'; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(content)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(content)


if __name__ == '__main__':
    with ThreadingHTTPServer(('127.0.0.1', PORT), Handler) as server:
        server.timeout = 15
        server.activity = monotonic()
        while monotonic() - server.activity < 3600:
            server.handle_request()
