"""Exercise a real loopback server without touching any existing service."""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener


def test_startup_and_shutdown() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    log = tempfile.TemporaryFile()
    proc = subprocess.Popen([
        sys.executable, "-m", "sanic", "app.main:create_app", "--factory",
        "--workers", "2", "--host", "127.0.0.1", "--port", str(port),
    ], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        client = build_opener(ProxyHandler({}))
        deadline = time.monotonic() + 60
        # The listener can accept traffic before both workers finish startup.
        while os.pread(log.fileno(), 65536, 0).count(b"Worker ready") < 2:
            assert proc.poll() is None and time.monotonic() < deadline, os.pread(
                log.fileno(), 65536, 0
            )
            time.sleep(0.2)
        with client.open(f"http://127.0.0.1:{port}/health", timeout=5) as response:
            assert response.status == 200
            assert json.load(response)["data"] == {"status": "ok"}
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise
        finally:
            log.close()
    assert proc.returncode == 0
