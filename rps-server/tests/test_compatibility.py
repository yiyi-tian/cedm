#!/usr/bin/env python3
"""Preserved behavior: streaming uploads, persistent pool, idle WebSockets.

RPS_TEST_TIMEOUTS=1 additionally checks the real 60-second pool expiry.
"""
import hashlib
import http.client
import os
from pathlib import Path
import shlex
import signal
import socket
import socketserver
import subprocess
import tempfile
import threading
import time

from test_http_protocol import connect_retry
from test_websocket_integration import recv_until

from test_support import reactor_config, reactor_threads, expected_threads

ROOT = Path(__file__).resolve().parents[1]
PID = Path('/tmp/rps.pid')
FIRST_BODY = threading.Event()
HOLD_ENTERED = threading.Event()
RELEASE_HOLD = threading.Event()
ERRORS = []


class Backend(socketserver.StreamRequestHandler):
    def handle(self):
        with self.server.counter_lock:
            self.server.counter += 1
            connection_id = self.server.counter
        self.request.settimeout(75)
        try:
            while True:
                first = self.rfile.readline()
                if not first:
                    return
                method, path, _ = first.split()
                fields = {}
                while True:
                    line = self.rfile.readline()
                    if line == b'\r\n':
                        break
                    if not line:
                        return
                    key, value = line.split(b':', 1)
                    fields[key.lower()] = value.strip()
                if path == b'/ws':
                    self.request.sendall(b'HTTP/1.1 101 Switching Protocols\r\n'
                                         b'Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n')
                    while True:
                        data = self.request.recv(8192)
                        if not data:
                            return
                        self.request.sendall(data)
                digest = hashlib.sha256()
                total = 0
                chunked = fields.get(b'transfer-encoding') == b'chunked'
                remaining = int(fields.get(b'content-length', b'0'))
                while chunked or remaining:
                    if chunked:
                        line = self.rfile.readline()
                        if not line:
                            return
                        remaining = int(line.split(b';', 1)[0], 16)
                        if not remaining:
                            while self.rfile.readline() != b'\r\n':
                                pass
                            break
                    while remaining:
                        data = self.rfile.read(min(remaining, 8192))
                        if not data:
                            return
                        digest.update(data)
                        total += len(data)
                        remaining -= len(data)
                        FIRST_BODY.set()
                    if chunked:
                        assert self.rfile.read(2) == b'\r\n'
                if path == b'/hold':
                    HOLD_ENTERED.set()
                    assert RELEASE_HOLD.wait(8)
                if path == b'/304':
                    self.request.sendall(b'HTTP/1.1 304 Not Modified\r\nContent-Length: 123\r\n\r\n')
                    continue
                payload = (f'{total}:{digest.hexdigest()}' if method == b'POST' else str(connection_id)).encode()
                response = b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(payload)).encode() + b'\r\n\r\n' + payload
                if path == b'/dirty':
                    response += b'unsolicited bytes'
                self.request.sendall(response)
                if path == b'/close':
                    return
        except (ConnectionError, TimeoutError):
            return
        except Exception as exc:
            ERRORS.append(exc)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        self.counter = 0
        self.counter_lock = threading.Lock()
        super().__init__(('127.0.0.1', 0), Backend)


def response(sock):
    result = http.client.HTTPResponse(sock)
    result.begin()
    return result.status, result.read()


def request(port, path='/id'):
    with socket.create_connection(('127.0.0.1', port), timeout=8) as sock:
        sock.sendall(f'GET {path} HTTP/1.1\r\nHost: test\r\n\r\n'.encode())
        return response(sock)


def upload(port, chunked):
    data = bytes(range(256)) * (2 * 4096 + 1)
    FIRST_BODY.clear()
    with socket.create_connection(('127.0.0.1', port), timeout=8) as sock:
        framing = 'Transfer-Encoding: chunked' if chunked else f'Content-Length: {len(data)}'
        sock.sendall(f'POST /upload HTTP/1.1\r\nHost: test\r\n{framing}\r\n\r\n'.encode())
        if chunked:
            sock.sendall(f'{len(data):x};test=stream\r\n'.encode())
        sock.sendall(data[:16384])
        assert FIRST_BODY.wait(3), 'backend must see body before upload completes'
        assert request(port)[0] == 200, 'slow upload blocked an independent request'
        sock.sendall(data[16384:])
        if chunked:
            sock.sendall(b'\r\n0\r\nX-End: yes\r\n\r\n')
        assert response(sock) == (200, f'{len(data)}:{hashlib.sha256(data).hexdigest()}'.encode())


def main():
    if PID.exists():
        raise RuntimeError('refusing to overwrite existing PID file')
    backend = Server()
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    process = None
    with tempfile.TemporaryDirectory(prefix='rps-compat-') as temp:
        config = Path(temp) / 'rps.conf'
        config.write_text(reactor_config() + f'listen_ip = 127.0.0.1\nlisten_port = {port}\nbackend_pool_size = 1\n'
                          f'queue_capacity = 32\nmax_websocket_connections = 1\n'
                          f'route1 = / 127.0.0.1 {backend.server_address[1]}\n')
        with open(Path(temp) / 'run.log', 'w+') as output:
            try:
                command = shlex.split(os.environ.get('RPS_RUNNER', '')) + [str(ROOT / 'build' / 'rps'), 'start', '-c', str(config)]
                process = subprocess.Popen(command, cwd=temp, stdout=output, stderr=subprocess.STDOUT)
                connect_retry(port).close()
                server_pid = int(PID.read_text())
                assert len(list(Path(f'/proc/{server_pid}/task').iterdir())) == expected_threads()
                if reactor_threads() == 1:
                    first = request(port)
                    assert first == request(port), 'different clients should reuse the same backend'
                    with socket.create_connection(('127.0.0.1', port), timeout=8) as held:
                        held.sendall(b'GET /hold HTTP/1.1\r\nHost: test\r\n\r\n')
                        assert HOLD_ENTERED.wait(3)
                        temporary = request(port)
                        assert temporary != first, 'busy pool slot must not be shared'
                        RELEASE_HOLD.set()
                        assert response(held) == first
                    assert request(port) == first, 'temporary connection must not replace managed slot'
                upload(port, False)
                upload(port, True)
                assert request(port, '/304') == (304, b'')
                dirty = request(port, '/dirty')
                assert request(port) != dirty, 'unsolicited backend bytes must prevent reuse'
                stale = request(port, '/close')
                time.sleep(0.3)
                assert request(port) != stale, 'backend EOF must invalidate the pooled socket'
                print('PASS: CL/chunked >2 MiB streaming uploads, dirty/stale pool, 304; cross-client/full-pool checks in single mode')
                with socket.create_connection(('127.0.0.1', port), timeout=25) as ws:
                    ws.sendall(b'GET /ws HTTP/1.1\r\nHost: test\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n')
                    assert recv_until(ws, b'\r\n\r\n').startswith(b'HTTP/1.1 101')
                    with socket.create_connection(('127.0.0.1', port), timeout=8) as extra:
                        extra.sendall(b'GET /ws HTTP/1.1\r\nHost: test\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n')
                        assert response(extra)[0] == 503
                    time.sleep(16)
                    ws.sendall(b'still-alive')
                    assert ws.recv(64) == b'still-alive'
                    assert len(list(Path(f'/proc/{server_pid}/task').iterdir())) == expected_threads()
                    assert request(port)[0] == 200
                print('PASS: idle WebSocket survives 16s; session cap, configured thread count and independent HTTP')
                time.sleep(0.3)
                stable = len(list(Path(f'/proc/{server_pid}/fd').iterdir()))
                for _ in range(40):
                    assert request(port)[0] == 200
                time.sleep(0.3)
                assert len(list(Path(f'/proc/{server_pid}/fd').iterdir())) == stable
                if os.environ.get('RPS_TEST_TIMEOUTS') == '1':
                    before = request(port)
                    time.sleep(61)
                    assert request(port) != before, 'idle backend must expire after 60s'
                    print('PASS: 60s idle pool expiry')
                occupied = []
                try:
                    for _ in range(32):
                        sock = socket.create_connection(('127.0.0.1', port), timeout=3)
                        sock.sendall(b'GET / HTTP/1.1\r\nHost:')
                        occupied.append(sock)
                    time.sleep(0.2)
                    with socket.create_connection(('127.0.0.1', port), timeout=3) as overflow:
                        try:
                            assert overflow.recv(1) == b''
                        except ConnectionResetError:
                            pass
                finally:
                    for sock in occupied:
                        sock.close()
                time.sleep(0.3)
                assert request(port)[0] == 200, 'capacity must recover after clients disconnect'
                print('PASS: active-client capacity rejects overflow and recovers')
                os.kill(server_pid, signal.SIGTERM)
                process.wait(timeout=10)
                assert process.returncode == 0 and not PID.exists()
                assert not ERRORS, ERRORS
                print('PASS: stable descriptor count including idle pool; shutdown cleanup')
            except Exception:
                output.flush()
                output.seek(0)
                print(output.read()[-10000:])
                raise
            finally:
                RELEASE_HOLD.set()
                if process and process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
                backend.shutdown()
                backend.server_close()


if __name__ == '__main__':
    main()
