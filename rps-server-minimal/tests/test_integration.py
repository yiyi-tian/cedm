#!/usr/bin/env python3

import os
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PID_FILE = Path("/tmp/rps-minimal.pid")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def receive_until(sock, marker):
    data = bytearray()
    while marker not in data:
        chunk = sock.recv(8192)
        if not chunk:
            raise AssertionError(f"connection closed before {marker!r}: {bytes(data)!r}")
        data.extend(chunk)
    return bytes(data)


def receive_all(sock):
    data = bytearray()
    while True:
        try:
            chunk = sock.recv(8192)
        except ConnectionResetError:
            return bytes(data)
        if not chunk:
            return bytes(data)
        data.extend(chunk)


def parse_request(connection):
    data = receive_until(connection, b"\r\n\r\n")
    header_end = data.index(b"\r\n\r\n") + 4
    header = data[:header_end]
    extra = data[header_end:]
    request_line = header.split(b"\r\n", 1)[0]
    path = request_line.split()[1].decode()
    content_length = 0
    for line in header.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            content_length = int(line.split(b":", 1)[1].strip())
    body = bytearray(extra[:content_length])
    while len(body) < content_length:
        body.extend(connection.recv(content_length - len(body)))
    return path, bytes(body), extra


class Backend:
    def __init__(self, port, name=b"general"):
        self.port = port
        self.name = name
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", port))
        self.listener.listen()
        self.listener.settimeout(0.2)
        self.stopping = threading.Event()
        self.slow_started = threading.Event()
        self.release_slow = threading.Event()
        self.websocket_received = bytearray()
        self.websocket_first = threading.Event()
        self.post_bodies = []
        self.connections = 0
        self.lock = threading.Lock()
        self.workers = []
        self.thread = threading.Thread(target=self.accept_loop, daemon=True)

    def start(self):
        self.thread.start()

    def accept_loop(self):
        while not self.stopping.is_set():
            try:
                connection, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                self.connections += 1
            worker = threading.Thread(target=self.handle, args=(connection,), daemon=True)
            self.workers.append(worker)
            worker.start()

    def handle(self, connection):
        connection.settimeout(3)
        try:
            path, body, extra = parse_request(connection)
            if path == "/api/slow":
                self.slow_started.set()
                if not self.release_slow.wait(3):
                    raise AssertionError("slow request was never released")
                self.http_response(connection, b"slow")
            elif path == "/api/fast":
                self.http_response(connection, b"fast")
            elif path == "/api/post":
                self.post_bodies.append(body)
                self.http_response(connection, body)
            elif path == "/ws":
                connection.sendall(
                    b"HTTP/1.1 101 Switching Protocols\r\n"
                    b"Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
                    b"backend-first"
                )
                header_end = extra.find(b"first-frame")
                if header_end >= 0:
                    self.websocket_received.extend(extra[header_end:])
                    self.websocket_first.set()
                while b"later-frame" not in self.websocket_received:
                    chunk = connection.recv(8192)
                    if not chunk:
                        return
                    self.websocket_received.extend(chunk)
                    if b"first-frame" in self.websocket_received:
                        self.websocket_first.set()
                connection.sendall(b"echo-ok")
            elif path == "/api/special/item":
                self.http_response(connection, self.name)
            else:
                self.http_response(connection, b"unknown", status=b"404 Not Found")
        finally:
            connection.close()

    @staticmethod
    def http_response(connection, body, status=b"200 OK"):
        connection.sendall(
            b"HTTP/1.1 " + status + b"\r\nContent-Length: " +
            str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
        )

    def close(self):
        self.stopping.set()
        self.listener.close()
        self.thread.join(timeout=2)
        for worker in self.workers:
            worker.join(timeout=3)


def request(port, raw):
    with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
        sock.settimeout(3)
        sock.sendall(raw)
        return receive_all(sock)


def assert_status(response, status):
    expected = f"HTTP/1.1 {status} ".encode()
    if not response.startswith(expected):
        raise AssertionError(f"expected HTTP {status}, got {response!r}")


def wait_for_server(port, process):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"rps exited early with {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return
        except OSError:
            time.sleep(0.02)
    raise AssertionError("rps did not start")


def run_tests(proxy_port, backend):
    post = request(
        proxy_port,
        b"POST /api/post HTTP/1.1\r\nHost: test\r\nContent-Length: 11\r\n\r\nhello world",
    )
    assert_status(post, 200)
    assert post.endswith(b"hello world")
    assert backend.post_bodies == [b"hello world"]

    slow = socket.create_connection(("127.0.0.1", proxy_port), timeout=2)
    slow.settimeout(3)
    slow.sendall(b"GET /api/slow HTTP/1.1\r\nHost: test\r\n\r\n")
    assert backend.slow_started.wait(2)
    fast = request(proxy_port, b"GET /api/fast HTTP/1.1\r\nHost: test\r\n\r\n")
    assert fast.endswith(b"fast"), fast
    backend.release_slow.set()
    assert receive_all(slow).endswith(b"slow")
    slow.close()

    chunked = request(
        proxy_port,
        b"POST /api/post HTTP/1.1\r\nHost: test\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
    )
    assert_status(chunked, 501)
    expect = request(
        proxy_port,
        b"POST /api/post HTTP/1.1\r\nHost: test\r\nContent-Length: 0\r\nExpect: 100-continue\r\n\r\n",
    )
    assert_status(expect, 417)
    missing = request(proxy_port, b"GET /missing-prefix HTTP/1.1\r\nHost: test\r\n\r\n")
    assert_status(missing, 404)
    special = request(proxy_port, b"GET /api/special/item HTTP/1.1\r\nHost: test\r\n\r\n")
    assert special.endswith(b"special"), special

    oversized = request(
        proxy_port,
        b"GET / HTTP/1.1\r\nHost: test\r\nX-Large: " + b"x" * 17000,
    )
    assert_status(oversized, 431)

    with socket.create_connection(("127.0.0.1", proxy_port), timeout=2) as websocket:
        websocket.settimeout(3)
        websocket.sendall(
            b"GET /ws HTTP/1.1\r\nHost: test\r\n"
            b"Connection: keep-alive, Upgrade\r\nUpgrade: websocket\r\n\r\n"
            b"first-frame"
        )
        handshake = receive_until(websocket, b"backend-first")
        assert b"101 Switching Protocols" in handshake
        assert backend.websocket_first.wait(2)
        websocket.sendall(b"later-frame")
        echoed = receive_until(websocket, b"echo-ok")
        assert b"echo-ok" in echoed

    assert backend.connections >= 4


def main():
    proxy_port = free_port()
    backend_port = free_port()
    special_backend_port = free_port()
    backend = Backend(backend_port)
    special_backend = Backend(special_backend_port, name=b"special")
    backend.start()
    special_backend.start()
    PID_FILE.unlink(missing_ok=True)

    with tempfile.TemporaryDirectory(prefix="rps-minimal-") as directory:
        config = Path(directory) / "rps.conf"
        config.write_text(
            f"listen_ip = 127.0.0.1\nlisten_port = {proxy_port}\n"
            f"route1 = /api 127.0.0.1 {backend_port}\n"
            f"route2 = /ws 127.0.0.1 {backend_port}\n"
            f"route3 = /api/special 127.0.0.1 {special_backend_port}\n",
            encoding="utf-8",
        )
        environment = os.environ.copy()
        process = subprocess.Popen(
            [str(ROOT / "build" / "rps"), "start", "-c", str(config)],
            cwd=directory,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
        )
        try:
            wait_for_server(proxy_port, process)
            run_tests(proxy_port, backend)
            stopped = subprocess.run([str(ROOT / "build" / "rps"), "stop"], check=False)
            assert stopped.returncode == 0
            process.wait(timeout=3)
            assert process.returncode == 0
            assert not PID_FILE.exists()
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=3)
            output, errors = process.communicate()
            if process.returncode != 0:
                raise AssertionError(
                    f"rps failed with {process.returncode}\nstdout={output!r}\nstderr={errors!r}"
                )
            backend.release_slow.set()
            backend.close()
            special_backend.close()
            PID_FILE.unlink(missing_ok=True)

    print("PASS: minimal thread-per-connection HTTP and WebSocket proxy")


if __name__ == "__main__":
    main()
