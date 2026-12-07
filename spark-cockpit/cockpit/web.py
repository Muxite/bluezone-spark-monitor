"""The wall: one page, a JSON state endpoint, a live stream (Server-Sent Events), and POST endpoints for posts and chat.

No token for now: anyone who can reach the port can view, post and chat. Every post and message carries a name.
"""
import hashlib, json, subprocess, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from . import board, queue, vitals

WEB = Path(__file__).resolve().parent.parent / 'web'
PAGE = WEB / 'index.html'
STATIC = {'/tv': ('tv.html', 'text/html; charset=utf-8'), '/common.js': ('common.js', 'application/javascript; charset=utf-8')}


def state(long=False, recent=False):
    st = json.loads(queue.STATUS.read_text()) if queue.STATUS.exists() else None
    posts = board.tail(board.POSTS, 3000)
    msgs = board.chat(80)
    beat = st['daemon']['beat'] if st else 0
    return dict(now=queue.now(), daemon_ok=bool(st) and time.time() - beat < 4 * st['config']['poll_s'], status=st,
                vitals=vitals.history(6 * 3600 if long else 3600, 240 if long else 180, recent_seconds=45 if recent else 0),
                board=board.views(posts), tape=board.tape(200, posts[-200:], msgs)[::-1],
                chat=msgs, pending=len(board.pending(msgs)))


def tailscale_ip():
    out = subprocess.run(['tailscale', 'ip', '-4'], capture_output=True, text=True).stdout.split()
    return out[0] if out else '127.0.0.1'


class Handler(BaseHTTPRequestHandler):
    server_version = 'spark-cockpit'
    get_state = staticmethod(state)

    def _send(self, code, body, ctype='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == '/':
            return self._send(200, PAGE.read_bytes(), 'text/html; charset=utf-8')
        if u.path in STATIC:
            name, ctype = STATIC[u.path]
            return self._send(200, (WEB / name).read_bytes(), ctype)
        if u.path == '/api/state':
            params = parse_qs(u.query)
            return self._send(200, self.get_state(long='long' in params, recent='recent' in params))
        if u.path == '/api/log':
            q = parse_qs(u.query)
            try:
                j = queue.job(q.get('job', [''])[0])
            except SystemExit as e:
                return self._send(404, dict(error=str(e)))
            log = Path(j.get('log') or '')
            n = min(int(q.get('n', ['200'])[0]), 2000)
            text = log.read_text(errors='replace').splitlines()[-n:] if log.is_file() else ['(no log file)']
            return self._send(200, dict(job=j, lines=text))
        if u.path == '/api/stream':
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            params = parse_qs(u.query)
            long, recent = 'long' in params, 'recent' in params
            last = None
            try:
                while True:
                    data = json.dumps(self.get_state(long=long, recent=recent), default=str)
                    digest = hashlib.md5(data.encode()).hexdigest()
                    if digest != last:
                        self.wfile.write(b'data: ' + data.encode() + b'\n\n')
                        last = digest
                    else:
                        self.wfile.write(b': keepalive\n\n')
                    self.wfile.flush()
                    time.sleep(3)
            except (BrokenPipeError, ConnectionResetError):
                return
        return self._send(404, dict(error='not found'))

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n > board.MAX_BYTES:
            return self._send(413, dict(error=f'larger than {board.MAX_BYTES} bytes'))
        try:
            body = json.loads(self.rfile.read(n) or b'{}')
        except ValueError:
            return self._send(400, dict(error='body is not JSON'))
        try:
            if self.path == '/api/post':
                posts = body if isinstance(body, list) else [body]
                done = []
                for p in posts[:50]:
                    post, warn = board.validate(p)
                    board.append(post)
                    done.append(dict(id=post['id'], warnings=warn))
                return self._send(200, dict(ok=True, posts=done))
            if self.path == '/api/chat':
                report = bool(body.get('report'))
                m = board.say('human', body.get('name'), 'Status report requested.' if report else body.get('text'), kind='report' if report else None)
                return self._send(200, dict(ok=True, id=m['id']))
        except board.Invalid as e:
            return self._send(e.code, dict(error=str(e), errors=e.errors))
        return self._send(404, dict(error='not found'))

    def log_message(self, *a):
        pass


def serve(host, port):
    host = tailscale_ip() if host == 'tailnet' else host
    print(f'http://{host}:{port}/', flush=True)
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    srv.serve_forever()
