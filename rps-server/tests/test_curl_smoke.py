#!/usr/bin/env python3
"""Start a simple Python backend and exercise the real proxy using curl -v.

Use 8001 when free; never stop someone else's service to obtain that port.
"""
import http.server
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import tempfile
import threading
import time

from test_support import reactor_config, reactor_threads, expected_threads

ROOT = Path(__file__).resolve().parents[1]
PID = Path('/tmp/rps.pid')


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'epoll proxy smoke ok\n'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def main():
    if PID.exists():
        raise RuntimeError('existing PID file')
    backend = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    with socket.socket() as reserve:
        try:
            reserve.bind(('127.0.0.1', 8001))
        except OSError:
            reserve.bind(('127.0.0.1', 0))
            print('NOTE: port 8001 is occupied; using a free port without touching the existing service')
        port = reserve.getsockname()[1]
    process = None
    with tempfile.TemporaryDirectory(prefix='rps-curl-') as temp:
        cfg = Path(temp)/'rps.conf'
        cfg.write_text(reactor_config() + f'listen_ip = 127.0.0.1\nlisten_port = {port}\nroute1 = / 127.0.0.1 {backend.server_port}\n')
        with open(Path(temp)/'rps.log', 'w') as logs:
            try:
                command = shlex.split(os.environ.get('RPS_RUNNER', '')) + [str(ROOT/'build'/'rps'), 'start', '-c', str(cfg)]
                process = subprocess.Popen(command, cwd=temp, stdout=logs, stderr=subprocess.STDOUT)
                deadline = time.monotonic()+5
                while True:
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                            break
                    except OSError:
                        if time.monotonic()>deadline:
                            raise
                        time.sleep(0.03)
                result = subprocess.run(['curl', '-v', '--max-time', '5', f'http://127.0.0.1:{port}/'], capture_output=True, text=True, check=True)
                assert result.stdout == 'epoll proxy smoke ok\n' and '< HTTP/1.0 200 OK' in result.stderr
                print(result.stderr)
                print(f'PASS: curl -v http://127.0.0.1:{port}/ -> Python backend -> 200 and exact body')
                os.kill(int(PID.read_text()), signal.SIGTERM); process.wait(timeout=5)
                assert process.returncode==0 and not PID.exists()
            finally:
                if process and process.poll() is None:
                    os.kill(int(PID.read_text()), signal.SIGTERM); process.wait(timeout=5)
                backend.shutdown(); backend.server_close()


if __name__ == '__main__':
    main()
