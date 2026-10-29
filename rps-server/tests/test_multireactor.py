#!/usr/bin/env python3
"""Ownership, global quotas, shutdown, configuration and test-only failure injection."""
import concurrent.futures
from contextlib import contextmanager
import http.client
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import socketserver
import subprocess
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
PID = Path('/tmp/rps.pid')


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError('condition timed out')
        time.sleep(.02)


class Backend(socketserver.StreamRequestHandler):
    def handle(self):
        with self.server.lock:
            self.server.sequence += 1
            identity = self.server.sequence
            self.server.live.add(identity)
        try:
            self.request.settimeout(90)
            while True:
                first = self.rfile.readline()
                if not first:
                    return
                fields = {}
                while True:
                    line = self.rfile.readline()
                    if line == b'\r\n':
                        break
                    if not line:
                        return
                    key, value = line.split(b':', 1)
                    fields[key.lower()] = value.strip()
                if first.split()[1].startswith(b'/ws'):
                    self.request.sendall(b'HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n')
                    while True:
                        data = self.request.recv(8192)
                        if not data:
                            return
                        self.request.sendall(data)
                remaining = int(fields.get(b'content-length', b'0'))
                while remaining:
                    data = self.rfile.read(min(remaining, 8192))
                    if not data:
                        return
                    remaining -= len(data)
                if first.split()[1] == b'/big':
                    payload = b'x' * (10 * 1024 * 1024)
                else:
                    payload = str(identity).encode()
                self.request.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(payload)).encode() + b'\r\n\r\n' + payload)
        except (OSError, ValueError):
            pass
        finally:
            with self.server.lock:
                self.server.live.discard(identity)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 256

    def __init__(self):
        self.lock = threading.Lock()
        self.sequence = 0
        self.live = set()
        super().__init__(('127.0.0.1', 0), Backend)

    def live_count(self):
        with self.lock:
            return len(self.live)


class Proxy:
    def __init__(self, temp, backend, threads, pool=8, capacity=32, fault=None):
        self.temp = Path(temp)
        self.log = self.temp / 'run.log'
        self.output = self.log.open('w')
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            self.port = reserve.getsockname()[1]
        config = self.temp / 'rps.conf'
        thread_config = '' if threads is None else f'reactor_threads = {threads}\n'
        config.write_text(thread_config + f'listen_ip = 127.0.0.1\nlisten_port = {self.port}\n'
                          f'backend_pool_size = {pool}\nqueue_capacity = {capacity}\nmax_websocket_connections = 2\n'
                          f'route1 = / 127.0.0.1 {backend.server_address[1]}\n')
        env = os.environ.copy()
        if fault:
            env['RPS_TEST_FAIL_POINT'], env['RPS_TEST_FAIL_AFTER'] = fault
        binary = ROOT / 'build' / ('rps-test' if fault else 'rps')
        command = shlex.split(os.environ.get('RPS_RUNNER', '')) + [str(binary), 'start', '-c', str(config)]
        self.process = subprocess.Popen(command, cwd=temp, stdout=self.output, stderr=subprocess.STDOUT, env=env)

    def ready(self, threads):
        wait_for(lambda: 'listening ' in self.log.read_text() or self.process.poll() is not None, 20)
        assert self.process.poll() is None, self.log.read_text()
        self.pid = int(PID.read_text())
        wait_for(lambda: len(list(Path(f'/proc/{self.pid}/task').iterdir())) == (1 if threads == 1 else threads + 1))

    def connect(self):
        return socket.create_connection(('127.0.0.1', self.port), timeout=8)

    def stop(self):
        self.process.send_signal(signal.SIGTERM)
        self.process.wait(timeout=15)
        assert self.process.returncode == 0, self.log.read_text()
        assert 'shutdown quotas clients=0 websockets=0 backends=0' in self.log.read_text()
        assert not PID.exists()

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
                raise
        self.output.close()


@contextmanager
def running(backend, threads, **kwargs):
    assert not PID.exists(), 'existing PID file'
    with tempfile.TemporaryDirectory(prefix='rps-multi-') as temp:
        proxy = Proxy(temp, backend, threads, **kwargs)
        try:
            proxy.ready(threads or 1)
            yield proxy
        except Exception:
            print(proxy.log.read_text()[-14000:])
            raise
        finally:
            proxy.close()
    wait_for(lambda: backend.live_count() == 0)


def request(sock, path='/id', close=False):
    ending = 'Connection: close\r\n' if close else ''
    sock.sendall(f'GET {path} HTTP/1.1\r\nHost: test\r\n{ending}\r\n'.encode())
    response = http.client.HTTPResponse(sock)
    response.begin()
    assert response.status == 200
    return response.read()


def websocket(proxy):
    sock = proxy.connect()
    sock.sendall(b'GET /ws HTTP/1.1\r\nHost: test\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n')
    data = b''
    while b'\r\n\r\n' not in data:
        part = sock.recv(8192)
        assert part
        data += part
    if data.startswith(b'HTTP/1.1 101'):
        return sock
    assert data.startswith(b'HTTP/1.1 503'), data
    sock.close()
    return None


def ownership_and_limits(backend, count):
    with running(backend, count) as proxy:
        clients = [proxy.connect() for _ in range(count)]
        try:
            for index, client in enumerate(clients):
                identity = request(client, f'/client{index}/a')
                assert request(client, f'/client{index}/b') == identity
            time.sleep(.1)
            logs = proxy.log.read_text()
            owners = []
            for index in range(count):
                matched = re.findall(r'\[HTTP\] worker=(\d+) .*path=/client' + str(index) + r'/[ab]\b', logs)
                assert len(matched) == 2 and matched[0] == matched[1], matched
                owners.append(matched[0])
            assert len(set(owners)) == count, owners
        finally:
            for client in clients:
                client.close()
        def short(_):
            with proxy.connect() as client:
                return bool(request(client, close=True))
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
            assert all(executor.map(short, range(160)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            tunnels = [sock for sock in executor.map(lambda _: websocket(proxy), range(8)) if sock]
        assert len(tunnels) == 2, len(tunnels)
        for sock in tunnels:
            sock.sendall(b'echo')
            assert sock.recv(4) == b'echo'
            sock.close()
        time.sleep(.3)
        # Exact global capacity, regardless of the number of workers.
        occupied = [proxy.connect() for _ in range(32)]
        try:
            time.sleep(.3)
            with proxy.connect() as extra:
                try:
                    assert extra.recv(1) == b''
                except ConnectionResetError:
                    pass
        finally:
            for sock in occupied:
                sock.close()
        time.sleep(.3)
        with proxy.connect() as client:
            assert request(client)
        # Stop with a WebSocket, partial upload, backpressured response and handoffs.
        active = [websocket(proxy), proxy.connect(), proxy.connect()]
        assert active[0] is not None
        active[1].sendall(b'POST /upload HTTP/1.1\r\nContent-Length: 1000000\r\n\r\npartial')
        active[2].sendall(b'GET /big HTTP/1.1\r\nHost: test\r\n\r\n')
        def handoff(_):
            try:
                sock = proxy.connect()
                sock.sendall(b'GET / HTTP/1.1\r\nHost:')
                return sock
            except OSError:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
            futures = [executor.submit(handoff, i) for i in range(80)]
            proxy.stop()
            active += [future.result() for future in futures]
        for sock in active:
            if sock:
                sock.close()
    print(f'PASS: reactors={count}, affinity/reuse, all workers active, handoff flood, global client/WS caps, active shutdown')


def fragmented_pool(backend):
    with running(backend, 4, pool=1) as proxy:
        clients = [proxy.connect() for _ in range(4)]
        pairs = []
        for client in clients:
            pairs.append((request(client), request(client)))
        assert sum(first == second for first, second in pairs) == 1, pairs
        for client in clients:
            client.close()
        wait_for(lambda: backend.live_count() == 1)
        if os.environ.get('RPS_TEST_TIMEOUTS') == '1':
            time.sleep(61)
            assert backend.live_count() == 0, 'private pool must expire before the backend timeout'
            with proxy.connect() as client:
                assert request(client)
        proxy.stop()
    print('PASS: total backend pool budget=1 with four workers; overflow connections are temporary')


def faults_and_config(backend):
    with running(backend, None) as proxy:
        with proxy.connect() as client:
            assert request(client)
        proxy.stop()
    for value in ('worker_count = 128', 'reactor_threads = 0', 'reactor_threads = 65', 'reactor_threads = 2junk'):
        with tempfile.TemporaryDirectory(prefix='rps-config-') as temp:
            config = Path(temp) / 'rps.conf'
            config.write_text(value + f'\nroute1 = / 127.0.0.1 {backend.server_address[1]}\n')
            result = subprocess.run([str(ROOT / 'build' / 'rps'), 'start', '-c', str(config)], cwd=temp, capture_output=True, timeout=10)
            assert result.returncode == 1 and b'reactor_threads' in result.stdout
            assert not PID.exists()
    for point, after in [('reactor_alloc', '2'), ('thread_create', '1'), ('reactor_poll', '0')]:
        with tempfile.TemporaryDirectory(prefix='rps-fault-') as temp:
            proxy = Proxy(temp, backend, 4, fault=(point, after))
            try:
                proxy.process.wait(timeout=20)
                assert proxy.process.returncode == 1, proxy.log.read_text()
                assert 'shutdown quotas clients=0 websockets=0 backends=0' in proxy.log.read_text()
                assert not PID.exists()
            finally:
                proxy.close()
    for point in ('handoff_alloc', 'connection_alloc', 'pool_alloc'):
        with running(backend, 4, capacity=1, fault=(point, '0')) as proxy:
            with proxy.connect() as client:
                if point == 'pool_alloc':
                    assert request(client)
                else:
                    try:
                        client.sendall(b'GET / HTTP/1.1\r\nHost: test\r\n\r\n')
                        assert client.recv(1) == b''
                    except ConnectionResetError:
                        pass
            time.sleep(.1)
            with proxy.connect() as client:
                assert request(client), 'failed allocation must release the global capacity reservation'
            proxy.stop()
    print('PASS: removed/invalid configuration, partial worker startup, reactor failure, allocation rollback')


def main():
    assert not PID.exists(), 'existing PID file'
    backend = Server()
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    try:
        for count in (1, 2, 4):
            ownership_and_limits(backend, count)
        fragmented_pool(backend)
        faults_and_config(backend)
    finally:
        backend.shutdown()
        backend.server_close()


if __name__ == '__main__':
    main()
