#!/usr/bin/env python3
"""Bounded full-duplex WebSocket byte tunnel and final-byte EOF drain."""
import signal
import os
import shlex
import socket
import subprocess
import tempfile
import threading
from pathlib import Path
from test_websocket_integration import listening_socket, connect_with_retry, recv_until, RPS_BINARY, PID_FILE

from test_support import reactor_config, reactor_threads, expected_threads


def main():
    if PID_FILE.exists():
        raise RuntimeError('existing PID file')
    backend = listening_socket()
    reserve = listening_socket(); port = reserve.getsockname()[1]; reserve.close()
    data = bytes(range(256)) * 4096
    errors = []

    def serve():
        try:
            s, _ = backend.accept()
            with s:
                s.settimeout(10)
                wire = recv_until(s, b'\r\n\r\n')
                body = wire.split(b'\r\n\r\n', 1)[1]
                s.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n')
                used = 0
                while used < len(data):
                    if not body:
                        body = s.recv(8192)
                    if not body:
                        raise AssertionError('early client EOF')
                    assert body == data[used:used+len(body)]
                    used += len(body)
                    s.sendall(body)
                    body = b''
                s.sendall(b'final-tail')
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=serve, daemon=True); thread.start()
    process = None
    with tempfile.TemporaryDirectory(prefix='rps-ws-flow-') as temp:
        cfg = Path(temp)/'rps.conf'
        cfg.write_text(reactor_config() + f'listen_ip = 127.0.0.1\nlisten_port = {port}\nroute1 = / 127.0.0.1 {backend.getsockname()[1]}\n')
        with open(Path(temp)/'run.log', 'w') as logs:
            try:
                command = shlex.split(os.environ.get('RPS_RUNNER', '')) + [str(RPS_BINARY), 'start', '-c', str(cfg)]
                process = subprocess.Popen(command, cwd=temp, stdout=logs, stderr=subprocess.STDOUT)
                with connect_with_retry(port) as client:
                    client.settimeout(10)
                    client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
                    client.sendall(b'GET /ws HTTP/1.1\r\nHost: t\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n')
                    response = recv_until(client, b'\r\n\r\n')
                    assert response.startswith(b'HTTP/1.1 101')
                    sender_errors = []
                    def send():
                        try:
                            client.sendall(data)
                        except Exception as exc:
                            sender_errors.append(exc)
                    sender = threading.Thread(target=send); sender.start()
                    out = response.split(b'\r\n\r\n', 1)[1]
                    while True:
                        part = client.recv(16384)
                        if not part:
                            break
                        out += part
                    sender.join(10)
                    assert not sender.is_alive() and not sender_errors
                    assert out == data+b'final-tail'
                thread.join(3)
                assert not thread.is_alive() and not errors, errors
                os.kill(int(PID_FILE.read_text()), signal.SIGINT); process.wait(timeout=5)
                assert process.returncode == 0 and not PID_FILE.exists()
                print('PASS: 1 MiB binary full-duplex WebSocket relay, backpressure, final bytes before EOF')
            finally:
                if process and process.poll() is None:
                    if PID_FILE.exists():
                        os.kill(int(PID_FILE.read_text()), signal.SIGTERM)
                    else:
                        process.terminate()
                    process.wait(timeout=10)
                backend.close()


if __name__ == '__main__':
    main()
