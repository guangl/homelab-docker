import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from media_arrival_status import build_status

STATE = Path('/state')
PORT = 7099
BUDGET_LIMIT = int(os.environ.get('EMBY_TRANSLATION_DAILY_LIMIT', '100'))


def status():
    return build_status(STATE, default_budget_limit=BUDGET_LIMIT)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        raw = payload.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        data = status()
        if path in ('/', '/status.json'):
            self._send(200, json.dumps(data, ensure_ascii=False))
        elif path == '/healthz':
            ok = data['state'] in ('ok', 'warn')
            self._send(200 if ok else 503, json.dumps({'ok': ok, 'state': data['state'], 'age_text': data['age_text']}, ensure_ascii=False))
        else:
            self._send(404, json.dumps({'error': 'not found'}))

    def log_message(self, *args):
        pass


if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()
