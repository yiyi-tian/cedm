#!/usr/bin/env python3
"""Run the real RPS binary with a disposable backend and client network."""

import base64
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

from integration import Lab, ROOT


def exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise RuntimeError("truncated stream")
    return data


class Backend(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = exact(self.rfile, int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Backend-ID", str(id(self.connection)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        accept = base64.b64encode(
            hashlib.sha1(
                (
                    self.headers["Sec-WebSocket-Key"]
                    + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
                ).encode()
            ).digest()
        ).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        for _ in range(3):
            assert exact(self.rfile, 2) == b"\x82\xff"
            length = struct.unpack("!Q", exact(self.rfile, 8))[0]
            mask = exact(self.rfile, 4)
            data = exact(self.rfile, length)
            decoded = bytes(value ^ mask[i % 4] for i, value in enumerate(data))
            self.wfile.write(b"\x82\x7f" + struct.pack("!Q", length) + decoded)
            self.wfile.flush()
        self.close_connection = True


def client():
    connection = http.client.HTTPConnection("198.18.253.1", 8001, timeout=15)
    identities = []
    for _ in range(3):
        body = b"a" * 262144
        connection.request("POST", "/echo", body)
        response = connection.getresponse()
        assert response.status == 200 and response.read() == body
        identities.append(response.getheader("X-Backend-ID"))
    assert len(set(identities)) == 1, identities
    connection.close()
    with socket.create_connection(("198.18.253.1", 8001), timeout=15) as sock:
        sock.sendall(
            b"GET /ws HTTP/1.1\r\nHost: test\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
            b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
        )
        stream = sock.makefile("rb")
        assert b"101" in stream.readline()
        while stream.readline() != b"\r\n":
            pass
        for _ in range(3):
            body = b"w" * 65536
            mask = b"abcd"
            masked = bytes(value ^ mask[i % 4] for i, value in enumerate(body))
            sock.sendall(b"\x82\xff" + struct.pack("!Q", len(body)) + mask + masked)
            assert exact(stream, 2) == b"\x82\x7f"
            assert struct.unpack("!Q", exact(stream, 8))[0] == len(body)
            assert exact(stream, len(body)) == body
        stream.close()
    print("PASS: real RPS HTTP keep-alive/backend reuse and WebSocket frames")


def main():
    if len(sys.argv) > 1:
        if sys.argv[1] == "backend":
            server = ThreadingHTTPServer(("198.18.253.2", 8000), Backend)
            print("READY", flush=True)
            server.serve_forever()
        else:
            client()
        return
    assert os.geteuid() == 0
    assert not Path(
        "/tmp/rps.pid"
    ).exists(), "do not interfere with an existing RPS instance"
    sys.path.insert(0, str(ROOT / "src"))
    from monitor import check_kernel

    check_kernel()
    lab = Lab()
    try:
        lab.setup()
        backend = subprocess.Popen(
            ["ip", "netns", "exec", lab.names[1], sys.executable, __file__, "backend"],
            stdout=subprocess.PIPE,
            text=True,
        )
        lab.processes.append(backend)
        assert backend.stdout.readline().strip() == "READY"
        with tempfile.TemporaryDirectory(prefix="cedm-proxy-") as temp:
            config = Path(temp) / "rps.conf"
            config.write_text(
                "listen_ip = 198.18.253.1\nlisten_port = 8001\nreactor_threads = 2\n"
                "route1 = / 198.18.253.2 8000\n"
            )
            with open(Path(temp) / "rps.log", "w+") as log:
                proxy = subprocess.Popen(
                    [
                        "ip",
                        "netns",
                        "exec",
                        lab.names[0],
                        str(ROOT.parent / "rps-server/build/rps"),
                        "start",
                        "-c",
                        str(config),
                    ],
                    cwd=temp,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                lab.processes.append(proxy)
                deadline = time.monotonic() + 10
                while True:
                    log.seek(0)
                    if "listening" in log.read():
                        break
                    assert proxy.poll() is None and time.monotonic() < deadline
                    time.sleep(0.05)
                lab.start_collector()
                result = subprocess.run(
                    [
                        "ip",
                        "netns",
                        "exec",
                        lab.names[2],
                        sys.executable,
                        __file__,
                        "client",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                assert result.returncode == 0, result.stderr
                print(result.stdout.strip(), flush=True)
                counts = lab.snapshot()
                assert lab.reference() == counts
                proxy.send_signal(signal.SIGTERM)
                proxy.wait(timeout=10)
                assert proxy.returncode == 0 and not Path("/tmp/rps.pid").exists()
                print(
                    "PASS: collector remains healthy; real proxy shutdown cleans PID",
                    flush=True,
                )
    finally:
        lab.close()


if __name__ == "__main__":
    main()
