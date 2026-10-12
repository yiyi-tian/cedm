#!/usr/bin/env python3

import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent.parent
RPS_BINARY = PROJECT_DIR / "rps"
PID_FILE = Path("/tmp/rps.pid")


def listening_socket():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    return sock


def recv_until(sock, marker):
    data = b""
    while marker not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise AssertionError("unexpected EOF")
        data += chunk
    return data


def connect_with_retry(port):
    deadline = time.monotonic() + 3
    while True:
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.settimeout(3)
        try:
            client.connect(("127.0.0.1", port))
            return client
        except OSError:
            client.close()
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.03)


def main():
    if PID_FILE.exists():
        raise RuntimeError(f"refusing to overwrite existing {PID_FILE}")

    backend_listener = listening_socket()
    backend_port = backend_listener.getsockname()[1]
    port_reservation = listening_socket()
    proxy_port = port_reservation.getsockname()[1]
    port_reservation.close()

    backend_received = []
    backend_errors = []
    backend_observed_shutdown = threading.Event()

    def mock_backend():
        try:
            connection, _ = backend_listener.accept()
            connection.settimeout(3)
            try:
                request = recv_until(connection, b"\r\n\r\n")
                request_header, buffered = request.split(b"\r\n\r\n", 1)
                if b"Upgrade: websocket" not in request_header or b"Connection: Upgrade" not in request_header:
                    raise AssertionError("proxy did not forward WebSocket upgrade headers")
                connection.sendall(
                    b"HTTP/1.1 101 Switching Protocols\r\n"
                    b"Upgrade: websocket\r\n"
                    b"Connection: Upgrade\r\n"
                    b"Sec-WebSocket-Accept: integration-test\r\n\r\n"
                    b"backend-extra"
                )
                while len(buffered) < len(b"client-to-backend"):
                    buffered += connection.recv(64)
                backend_received.append(buffered[:len(b"client-to-backend")])
                connection.sendall(b"backend-to-client")
                while connection.recv(64):
                    pass
                backend_observed_shutdown.set()
            finally:
                connection.close()
        except Exception as exc:  # Propagate thread failures to the main test thread.
            backend_errors.append(exc)
        finally:
            backend_listener.close()

    backend_thread = threading.Thread(target=mock_backend, daemon=True)
    backend_thread.start()

    process = None
    client = None
    try:
        with tempfile.TemporaryDirectory(prefix="rps-integration-") as temp_dir:
            config_path = Path(temp_dir) / "rps.conf"
            config_path.write_text(
                "listen_ip = 127.0.0.1\n"
                f"listen_port = {proxy_port}\n"
                "worker_count = 2\n"
                f"route1 = / 127.0.0.1 {backend_port}\n",
                encoding="utf-8",
            )
            process = subprocess.Popen(
                [str(RPS_BINARY), "start", "-c", str(config_path)],
                cwd=temp_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            client = connect_with_retry(proxy_port)
            client.sendall(
                b"GET /ws/connect HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Connection: Upgrade\r\n"
                b"Upgrade: websocket\r\n\r\n"
                b"client-to-backend"
            )

            response = recv_until(client, b"\r\n\r\n")
            while b"backend-extra" not in response:
                response += client.recv(4096)
            if not response.startswith(b"HTTP/1.1 101"):
                raise AssertionError(f"unexpected upgrade response: {response!r}")

            relayed = response.split(b"backend-extra", 1)[1]
            while len(relayed) < len(b"backend-to-client"):
                chunk = client.recv(64)
                if not chunk:
                    raise AssertionError("unexpected EOF before backend-to-client payload")
                relayed += chunk
            if relayed != b"backend-to-client":
                raise AssertionError("backend-to-client relay mismatch")

            deadline = time.monotonic() + 1
            while not backend_received and time.monotonic() < deadline:
                time.sleep(0.01)
            if backend_received != [b"client-to-backend"]:
                raise AssertionError(f"client-to-backend relay mismatch: {backend_received!r}")

            started = time.monotonic()
            process.send_signal(signal.SIGTERM)
            output, _ = process.communicate(timeout=3)
            elapsed = time.monotonic() - started
            if process.returncode != 0:
                raise AssertionError(f"rps exited with {process.returncode}\n{output}")
            if ("Shutdown requested for 1 active tunnel(s)" not in output and
                    "Tunnel rejected because server is shutting down" not in output):
                raise AssertionError(f"missing tunnel shutdown evidence\n{output}")
            for expected_log in ("WebSocket tunnel closed", "Server shutdown complete"):
                if expected_log not in output:
                    raise AssertionError(f"missing log {expected_log!r}\n{output}")

            backend_thread.join(timeout=2)
            if backend_errors:
                raise backend_errors[0]
            if not backend_observed_shutdown.is_set():
                raise AssertionError("backend did not observe tunnel shutdown")
            print(
                "PASS: WebSocket upgrade, extra data, bidirectional relay, "
                f"and SIGTERM shutdown ({elapsed:.3f}s)"
            )
    finally:
        if client is not None:
            client.close()
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()
        backend_listener.close()
        backend_thread.join(timeout=1)
        if process is not None and PID_FILE.exists():
            try:
                if PID_FILE.read_text(encoding="utf-8").strip() == str(process.pid):
                    PID_FILE.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()
