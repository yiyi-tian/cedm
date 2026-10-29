#!/usr/bin/env python3
"""Real TCP integration: protocol boundaries, fairness, resource lifetime, backpressure.

RPS_RUNNER optionally prefixes the command (strace/valgrind); RPS_TEST_TIMEOUTS=1
adds actual idle and streaming timeout checks. No third-party Python modules required.
"""
import concurrent.futures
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

from test_support import reactor_config, reactor_threads, expected_threads

ROOT = Path(__file__).resolve().parents[1]
PID = Path('/tmp/rps.pid')
BIG = b'z' * (10 * 1024 * 1024)
RECORDS = []
BACKEND_GONE = threading.Event()


def read_header(s):
    buf = b''
    while b'\r\n\r\n' not in buf:
        part = s.recv(8192)
        if not part:
            raise EOFError()
        buf += part
    return buf.split(b'\r\n\r\n', 1)


class Backend(socketserver.BaseRequestHandler):
    def handle(self):
        s = self.request
        s.settimeout(35)
        try:
            header, body = read_header(s)
            path = header.split(b' ')[1].decode()
            fields = dict(line.split(b':', 1) for line in header.split(b'\r\n')[1:])
            length = int(fields.get(b'Content-Length', b'0'))
            while len(body) < length:
                part = s.recv(8192)
                if not part:
                    raise EOFError()
                body += part
            RECORDS.append((path, header, body))
            if path.startswith('/slow'):
                time.sleep(2)
            if path == '/disconnect':
                while s.recv(8192):
                    pass
                BACKEND_GONE.set()
                return
            if path == '/stall':
                s.recv(1)
                return
            if path == '/trickle':
                s.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 128\r\nConnection: close\r\n\r\n')
                for _ in range(128):
                    s.sendall(b'x')
                    time.sleep(0.25)
                return
            if path == '/truncated':
                s.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nshort')
                return
            if path == '/oversized':
                s.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 9437184\r\n\r\n')
                return
            if path == '/eof':
                s.sendall(b'HTTP/1.0 200 OK\r\n\r\neof-body')
                time.sleep(.2)  # EOF arrives after the client output queue has drained.
                return
            if path == '/chunkbad':
                s.sendall(b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nX\r\nbad')
                return
            if path == '/chunk-fragment':
                wire = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3;foo=bar\r\nabc\r\n0\r\nX-End: yes\r\n\r\n'
                for i in range(0, len(wire), 3):
                    s.sendall(wire[i:i+3])
                    time.sleep(0.002)
                return
            if path == '/chunkoversized':
                s.sendall(b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n900000\r\n')
                return
            if path == '/interim-many':
                s.sendall((b'HTTP/1.1 103 Early Hints\r\nLink: <' + b'x' * 400 + b'>\r\n\r\n') * 600)
                headers = b''.join(b'X-Test-' + str(i).encode() + b': ' + b'y' * 450 + b'\r\n' for i in range(55))
                s.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n' + headers + b'\r\nok')
                return
            if path == '/interim':
                s.sendall(b'HTTP/1.1 103 Early Hints\r\nLink: </a>\r\n\r\n')
            if path == '/204':
                s.sendall(b'HTTP/1.1 204 No Content\r\n\r\n')
                return
            payload = BIG if path == '/big' else body if path == '/echo' else b'ok'
            response = b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(payload)).encode() + b'\r\nConnection: close\r\n\r\n'
            s.sendall(response)
            if not header.startswith(b'HEAD '):
                s.sendall(payload)
        except (OSError, EOFError):
            pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 256


def raw(port, wire, fragments=False):
    with socket.create_connection(('127.0.0.1', port), timeout=8) as s:
        if fragments:
            for i in range(0, len(wire), 7):
                s.sendall(wire[i:i+7])
                time.sleep(0.001)
        else:
            s.sendall(wire)
        out = b''
        while True:
            try:
                part = s.recv(65536)
            except ConnectionResetError:
                break
            if not part:
                return out
            out += part
        return out


def request(port, path='/', method='GET', body=None):
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=8)
    try:
        c.request(method, path, body=body)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def main():
    if PID.exists():
        raise RuntimeError('an existing /tmp/rps.pid must not be overwritten')
    backend = Server(('127.0.0.1', 0), Backend)
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    unavailable = socket.socket()
    unavailable.bind(('127.0.0.1', 0))  # deliberately not listening
    saturated = socket.socket()
    saturated.bind(('127.0.0.1', 0))
    saturated.listen(1)
    blockers = []
    for _ in range(4):
        b = socket.socket()
        b.setblocking(False)
        b.connect_ex(saturated.getsockname())
        blockers.append(b)
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        port = reserve.getsockname()[1]
    process = None
    with tempfile.TemporaryDirectory(prefix='rps-epoll-') as temp:
        cfg = Path(temp) / 'rps.conf'
        cfg.write_text(reactor_config() + f'listen_ip = 127.0.0.1\nlisten_port = {port}\nconnect_timeout = 1\nqueue_capacity = 512\n'
                       f'route1 = / 127.0.0.1 {backend.server_address[1]}\n'
                       f'route2 = /fail 127.0.0.1 {unavailable.getsockname()[1]}\n'
                       f'route3 = /connect-timeout 127.0.0.1 {saturated.getsockname()[1]}\n')
        output = open(Path(temp) / 'process.log', 'w+')
        try:
            command = shlex.split(os.environ.get('RPS_RUNNER', '')) + [str(ROOT / 'build' / 'rps'), 'start', '-c', str(cfg)]
            process = subprocess.Popen(command, cwd=temp, stdout=output, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 10
            while True:
                try:
                    if PID.exists() and request(port) == (200, b'ok'):
                        break
                except OSError:
                    pass
                if time.monotonic() > deadline or process.poll() is not None:
                    raise AssertionError('startup failed')
                time.sleep(0.03)
            server_pid = int(PID.read_text())
            fd_dir = Path(f'/proc/{server_pid}/fd')
            time.sleep(0.1)
            baseline = len(list(fd_dir.iterdir()))
            assert len(list(Path(f'/proc/{server_pid}/task').iterdir())) == expected_threads()
            assert request(port, '/echo', 'POST', b'a\0b'*4096) == (200, b'a\0b'*4096)
            assert request(port, '/echo', 'POST', b'b'*(2*1048576)) == (200, b'b'*(2*1048576))
            assert request(port, '/chunk-fragment') == (200, b'abc')
            response = raw(port, b'POST /echo HTTP/1.1\r\nHost: original\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello', True)
            assert response.endswith(b'hello')
            observed = [h for path, h, _ in RECORDS if path == '/echo'][-1]
            assert b'X-Forwarded-Host: original' in observed and b'X-Real-IP: 127.0.0.1' in observed
            assert request(port, '/', 'HEAD') == (200, b'')
            assert request(port, '/204') == (204, b'')
            assert request(port, '/eof') == (200, b'eof-body')
            response = raw(port, b'GET /interim HTTP/1.1\r\nHost: t\r\nConnection: close\r\n\r\n')
            assert b'103 Early Hints' in response and response.endswith(b'ok')
            print('PASS: CL binary bodies, fragmented request, forwarding headers, HEAD/204/EOF/103')
            for version, connection in [('HTTP/1.1', ''), ('HTTP/1.0', 'Connection: keep-alive\r\n')]:
                with socket.create_connection(('127.0.0.1', port), timeout=8) as s:
                    stream = s.makefile('rb')
                    for _ in range(100):
                        s.sendall(f'GET / HTTP/1.0\r\nHost: t\r\n{connection}\r\n'.replace('HTTP/1.0', version).encode())
                        r = http.client.HTTPResponse(stream_socket(stream))
                        r.begin()
                        assert r.status == 200 and r.read() == b'ok'
                    assert stream.read(1) == b''
                    stream.close()
            print('PASS: HTTP/1.0 and 1.1 keep-alive, 100-request cap')
            with concurrent.futures.ThreadPoolExecutor(max_workers=40) as pool:
                slow = pool.submit(request, port, '/slow')
                time.sleep(0.08)
                started = time.monotonic()
                assert request(port) == (200, b'ok')
                assert not slow.done(), 'slow backend blocked the independent request'
                assert all(result == (200, b'ok') for result in pool.map(lambda _: request(port), range(120)))
                elapsed = time.monotonic() - started
                assert slow.result() == (200, b'ok')
            print(f'PASS: fast request while slow backend pending; 120 concurrent requests ({elapsed:.3f}s, correctness only)')
            for wire in [b'', b'GET / HTTP/1.1\r\nHost:']:
                s = socket.create_connection(('127.0.0.1', port)); s.sendall(wire); s.close()
            BACKEND_GONE.clear()
            s = socket.create_connection(('127.0.0.1', port))
            s.sendall(b'GET /disconnect HTTP/1.1\r\nHost: t\r\n\r\n')
            deadline = time.monotonic()+2
            while not any(p == '/disconnect' for p, _, _ in RECORDS) and time.monotonic()<deadline:
                time.sleep(0.01)
            s.close()
            assert BACKEND_GONE.wait(2), 'client close did not release backend'
            assert request(port, '/fail')[0] == 502
            assert request(port, '/connect-timeout')[0] == 504
            for path in ['/truncated', '/chunkbad', '/chunkoversized', '/oversized']:
                result = raw(port, f'GET {path} HTTP/1.1\r\nHost: t\r\n\r\n'.encode())
                assert len(result) < 200
            for wire, status in [
                (b'GET / HTTP/1.1\r\nX-Large: '+b'x'*33792, 431),
                (b'POST / HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 1\r\n\r\nx', 400),
                (b'POST / HTTP/1.1\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\nx', 400),
                (b'POST / HTTP/1.1\r\nTransfer-Encoding: gzip\r\n\r\n', 400),
                (b'POST / HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\nq\r\n', 400),
            ]:
                assert raw(port, wire).startswith(f'HTTP/1.1 {status}'.encode())
            print('PASS: disconnect cleanup, refused backend/502, connect timeout/504, truncated/malformed responses, buffer limits')
            with socket.create_connection(('127.0.0.1', port), timeout=8) as s:
                s.sendall(b'POST /echo HTTP/1.1\r\nHost: t\r\nContent-Length: 3\r\nExpect: 100-continue\r\nConnection: close\r\n\r\n')
                h, body = read_header(s)
                assert h.startswith(b'HTTP/1.1 100') and body == b''
                s.sendall(b'xyz')
                h, body = read_header(s)
                while len(body)<3:
                    body += s.recv(3-len(body))
                assert body == b'xyz'
            with socket.create_connection(('127.0.0.1', port), timeout=12) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
                s.sendall(b'GET /big HTTP/1.1\r\nHost: t\r\nConnection: close\r\n\r\n')
                time.sleep(0.5)  # fills the proxy kernel send buffer
                ticks_before = int(Path(f'/proc/{server_pid}/stat').read_text().split()[13])
                assert request(port) == (200, b'ok')
                time.sleep(0.5)
                ticks_after = int(Path(f'/proc/{server_pid}/stat').read_text().split()[13])
                assert ticks_after-ticks_before < 20, 'paused source appears to busy-loop'
                r = http.client.HTTPResponse(s); r.begin()
                assert r.read() == BIG
            print('PASS: Expect/100-continue, 10 MiB slow reader, independent request, no persistent busy loop')
            with socket.create_connection(('127.0.0.1', port), timeout=10) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16384)
                s.sendall(b'GET /interim-many HTTP/1.1\r\nHost: t\r\nConnection: close\r\n\r\n')
                time.sleep(0.4)
                before = int(Path(f'/proc/{server_pid}/stat').read_text().split()[13])
                time.sleep(0.4)
                after = int(Path(f'/proc/{server_pid}/stat').read_text().split()[13])
                assert after-before < 20, 'buffered headers must also apply read backpressure'
                result = b''
                while True:
                    part = s.recv(65536)
                    if not part:
                        break
                    result += part
                assert result.count(b'HTTP/1.1 103') == 600 and result.endswith(b'ok')
            print('PASS: interim-response flood and large final header under backpressure')
            if os.environ.get('RPS_TEST_TIMEOUTS') == '1':
                idle = socket.create_connection(('127.0.0.1', port), timeout=35)
                idle.sendall(b'GET / HTTP/1.1\r\nHost:')
                trickle = socket.create_connection(('127.0.0.1', port), timeout=35)
                trickle.sendall(b'GET /trickle HTTP/1.1\r\nHost: t\r\nConnection: close\r\n\r\n')
                begun = time.monotonic()
                assert idle.recv(1) == b''
                idle.close()
                received = b''
                while True:
                    part = trickle.recv(4096)
                    if not part:
                        break
                    received += part
                assert received.split(b'\r\n\r\n', 1)[1] == b'x' * 128
                trickle.close()
                duration = time.monotonic()-begun
                assert 31 <= duration < 38
                print(f'PASS: 15s client idle; streaming response survives beyond 30s ({duration:.2f}s)')
            time.sleep(0.3)
            assert len(list(fd_dir.iterdir())) == baseline, (baseline, len(list(fd_dir.iterdir())))
            print(f'PASS: fd count returns to baseline {baseline}; configured event-loop thread count')
            pending = socket.create_connection(('127.0.0.1', port), timeout=5)
            pending.sendall(b'GET /stall HTTP/1.1\r\nHost: t\r\n\r\n')
            half = socket.create_connection(('127.0.0.1', port), timeout=5)
            half.sendall(b'GET / HTTP/1.1\r\nHost:')
            time.sleep(0.1)
            assert len(list(fd_dir.iterdir())) >= baseline+3
            os.kill(server_pid, signal.SIGTERM)
            process.wait(timeout=10)
            assert pending.recv(1) == b'' and half.recv(1) == b''
            pending.close(); half.close()
            assert process.returncode == 0 and not PID.exists()
            output.flush(); output.seek(0); logs = output.read()
            assert 'send would block; wait EPOLLOUT' in logs, 'test failed to induce send EAGAIN'
            print('PASS: actual send EAGAIN recorded, SIGTERM cleans active/partial HTTP and removes PID')
            # Separate normal run tests legacy stop command, which sends SIGINT.
            process = subprocess.Popen([str(ROOT/'build'/'rps'), 'start', '-c', str(cfg)], cwd=temp, stdout=output, stderr=subprocess.STDOUT)
            deadline = time.monotonic()+5
            while not PID.exists() and time.monotonic()<deadline:
                time.sleep(0.02)
            assert PID.exists()
            time.sleep(0.1)
            subprocess.run([str(ROOT/'build'/'rps'), 'stop'], cwd=temp, check=True, stdout=subprocess.DEVNULL)
            process.wait(timeout=5)
            assert process.returncode == 0 and not PID.exists()
            print('PASS: ./rps stop / SIGINT cleanup')
        except Exception:
            output.flush(); output.seek(0)
            print(output.read()[-12000:])
            raise
        finally:
            if process and process.poll() is None:
                if PID.exists():
                    os.kill(int(PID.read_text()), signal.SIGTERM)
                process.wait(timeout=10)
            output.close()
            backend.shutdown(); backend.server_close()
            unavailable.close(); saturated.close()
            for b in blockers:
                b.close()


class stream_socket:
    """Give HTTPResponse the same retained stream across sequential requests."""
    def __init__(self, stream):
        self.stream = stream

    def makefile(self, mode):
        return borrowed_stream(self.stream)


class borrowed_stream:
    def __init__(self, stream):
        self.stream = stream

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def close(self):
        pass


if __name__ == '__main__':
    main()
