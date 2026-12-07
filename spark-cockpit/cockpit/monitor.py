"""Read-only cockpit telemetry for a machine that does not use the Spark job queue."""
import argparse
from collections import deque
from ipaddress import IPv4Address
import logging
from pathlib import Path
from threading import Lock, Thread
import time
from urllib.parse import urlparse

from . import board, queue, vitals, web

POLL_SECONDS = 5
HISTORY_SECONDS = 3600
MONITOR_ROUTES = frozenset(('/tv', '/common.js', '/api/state', '/api/stream'))


class Telemetry:
    def __init__(self):
        self.lock = Lock()
        self.samples = deque(maxlen=HISTORY_SECONDS // POLL_SECONDS + 1)
        self.status = None

    def collect(self):
        disk = previous = None
        config = dict(poll_s=POLL_SECONDS)
        while True:
            start = time.monotonic()
            try:
                sysinfo = queue.system(disk, start - previous if previous is not None else None)
                disk, previous = sysinfo.pop('_disk'), start
                sysinfo.pop('_procs')
                sample = vitals.sample(sysinfo, 0, 0, dict(budget_gb=0, hold=False))
                status = dict(sys=sysinfo, config=config, jobs=[], daemon=dict(beat=sample['t']))
                with self.lock:
                    self.status = status
                    self.samples.append(sample)
            except Exception:
                logging.exception('Could not collect telemetry')
            time.sleep(max(0, POLL_SECONDS - (time.monotonic() - start)))

    def state(self, long=False, recent=False):
        now = time.time()
        with self.lock:
            status = self.status
            rows = [row for row in self.samples if row['t'] >= now - HISTORY_SECONDS]
        healthy = status is not None and now - status['daemon']['beat'] < 4 * POLL_SECONDS
        return dict(now=queue.now(), daemon_ok=healthy, status=status, monitor_only=True,
                    vitals=vitals.thin(rows, 180, 45 if recent else 0, now), board=board.views([]),
                    tape=[], chat=[], pending=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', type=IPv4Address, default=IPv4Address('127.0.0.1'))
    parser.add_argument('--allow', type=IPv4Address, action='append', default=[], metavar='CLIENT')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--agent-workspace', type=Path)
    args = parser.parse_args()
    if args.agent_workspace and not args.agent_workspace.is_dir():
        parser.error('resident workspace must be an existing directory')
    if not args.host.is_loopback and (args.host.is_unspecified or not args.allow):
        parser.error('use a specific bind address and at least one --allow client')
    clients = {str(client) for client in args.allow} | {'127.0.0.1', str(args.host)}
    telemetry = Telemetry()

    class Handler(web.Handler):
        @staticmethod
        def get_state(**kwargs):
            state = telemetry.state(**kwargs)
            if args.agent_workspace:
                msgs = board.chat(80)
                posts = board.tail(board.POSTS, 3000)
                state.update(resident=True, chat=msgs, pending=len(board.pending(msgs)),
                             board=board.views(posts), tape=board.tape(200, posts[-200:], msgs)[::-1])
            return state

        def do_GET(self):
            if self.client_address[0] not in clients:
                return self._send(403, dict(error='client not allowed'))
            if urlparse(self.path).path not in MONITOR_ROUTES:
                return self._send(404, dict(error='not found'))
            return super().do_GET()

        def do_POST(self):
            if not args.agent_workspace or self.path != '/api/chat':
                return self._send(405, dict(error='read-only telemetry'))
            if self.client_address[0] not in clients:
                return self._send(403, dict(error='client not allowed'))
            # A custom header requires a browser preflight for cross-origin requests.
            # Only the configured tailnet client or loopback can submit questions.
            if self.headers.get('X-Cockpit-Question') != '1':
                return self._send(403, dict(error='cockpit question header required'))
            if not self.headers.get('Content-Length', '').isdigit():
                return self._send(400, dict(error='valid content length required'))
            return super().do_POST()

    with web.ThreadingHTTPServer((str(args.host), args.port), Handler) as server:
        Thread(target=telemetry.collect, daemon=True).start()
        print(f'Telemetry listening at http://{args.host}:{args.port}/tv', flush=True)
        if args.agent_workspace:
            from .blue_resident import watch
            Thread(target=watch, args=(args.agent_workspace.resolve(), telemetry), daemon=True).start()
        server.serve_forever()


if __name__ == '__main__':
    main()
