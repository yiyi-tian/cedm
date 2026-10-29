#!/usr/bin/env python3

import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from test_support import reactor_config, reactor_threads, expected_threads

ROOT = Path(__file__).resolve().parent.parent
PID_FILE = Path("/tmp/rps.pid")


def listener():
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    return sock


def read_header(sock, buffered=b""):
    while b"\r\n\r\n" not in buffered:
        buffered += sock.recv(4096)
    header, buffered = buffered.split(b"\r\n\r\n", 1)
    return header, buffered


def read_chunked(sock, buffered):
    raw = b""
    while True:
        while b"\r\n" not in buffered:
            buffered += sock.recv(4096)
        line, buffered = buffered.split(b"\r\n", 1)
        raw += line + b"\r\n"
        size = int(line.split(b";", 1)[0], 16)
        needed = size + 2
        while len(buffered) < needed:
            buffered += sock.recv(4096)
        raw += buffered[:needed]
        buffered = buffered[needed:]
        if size == 0:
            while not raw.endswith(b"\r\n\r\n"):
                while b"\r\n" not in buffered:
                    buffered += sock.recv(4096)
                trailer, buffered = buffered.split(b"\r\n", 1)
                raw += trailer + b"\r\n"
            return raw, buffered


def connect_retry(port):
    deadline = time.monotonic() + 15
    while True:
        sock = socket.socket()
        sock.settimeout(3)
        try:
            sock.connect(("127.0.0.1", port))
            return sock
        except OSError:
            sock.close()
            if time.monotonic() > deadline:
                raise
            time.sleep(0.03)


def main():
    if PID_FILE.exists():
        raise RuntimeError(f"refusing to overwrite existing {PID_FILE}")
    backend = listener()
    backend_port = backend.getsockname()[1]
    reserved = listener()
    proxy_port = reserved.getsockname()[1]
    reserved.close()
    observed = []
    errors = []

    def serve_backend():
        try:
            conn, _ = backend.accept()
            conn.settimeout(3)
            buffered = b""
            header, buffered = read_header(conn, buffered)
            body, buffered = read_chunked(conn, buffered)
            observed.append((header.split(b"\r\n", 1)[0], body))
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                b"4\r\ntest\r\n0\r\nX-End: yes\r\n\r\n"
            )
            header, buffered = read_header(conn, buffered)
            observed.append((header.split(b"\r\n", 1)[0], b""))
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            conn.close()
        except Exception as exc:
            errors.append(exc)
        finally:
            backend.close()

    thread = threading.Thread(target=serve_backend, daemon=True)
    thread.start()
    process = None
    try:
        with tempfile.TemporaryDirectory(prefix="rps-http-") as temp_dir:
            config = Path(temp_dir) / "rps.conf"
            config.write_text(reactor_config() +
                f"listen_ip = 127.0.0.1\nlisten_port = {proxy_port}\n"
                f"route1 = / 127.0.0.1 {backend_port}\n",
                encoding="utf-8",
            )
            process = subprocess.Popen(
                [str(ROOT / "build" / "rps"), "start", "-c", str(config)], cwd=temp_dir,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            client = connect_retry(proxy_port)
            client.sendall(
                b"POST /one HTTP/1.1\r\nHost: test\r\nTransfer-Encoding: chunked\r\n"
                b"Trailer: X-Checksum\r\n\r\n"
                b"3;foo=bar\r\nabc\r\n2\r\nde\r\n0\r\nX-Checksum: 5\r\n\r\n"
                b"GET /two HTTP/1.1\r\nHost: test\r\nConnection: close\r\n\r\n"
            )
            response = b""
            while True:
                part = client.recv(4096)
                if not part:
                    break
                response += part
            client.close()
            if response.count(b"HTTP/1.1 200 OK") != 2 or b"4\r\ntest\r\n0\r\nX-End: yes\r\n\r\n" not in response or not response.endswith(b"ok"):
                raise AssertionError(f"bad pipelined responses: {response!r}")
            expected_body = b"3;foo=bar\r\nabc\r\n2\r\nde\r\n0\r\nX-Checksum: 5\r\n\r\n"
            if observed != [(b"POST /one HTTP/1.1", expected_body), (b"GET /two HTTP/1.1", b"")]:
                raise AssertionError(f"bad backend requests: {observed!r}")

            oversized = connect_retry(proxy_port)
            oversized.sendall(b"GET / HTTP/1.1\r\nX-Large: " + b"x" * (33 * 1024))
            rejection = oversized.recv(4096)
            oversized.close()
            if not rejection.startswith(b"HTTP/1.1 431"):
                raise AssertionError(f"expected 431, got {rejection!r}")

            process.send_signal(signal.SIGTERM)
            output, _ = process.communicate(timeout=3)
            if process.returncode != 0:
                raise AssertionError(output)
            thread.join(timeout=2)
            if errors:
                raise errors[0]
            print("PASS: chunked request/response, pipelining, and header limit")
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()
        backend.close()
        if process is not None and PID_FILE.exists() and PID_FILE.read_text().strip() == str(process.pid):
            PID_FILE.unlink()


if __name__ == "__main__":
    main()
