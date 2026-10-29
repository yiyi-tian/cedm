#!/usr/bin/env python3
"""Force actual kernel resource failures in a disposable network."""

import concurrent.futures
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from integration import Lab, ROOT, command


def run_case(ring_bytes, capacity, pause, clients):
    lab = Lab()
    try:
        lab.setup()
        os.environ["CEDM_TEST_RING_BYTES"] = str(ring_bytes)
        os.environ["CEDM_TEST_CONNECTION_CAPACITY"] = str(capacity)
        lab.start_collector()
        # Persistent listener accepts all connections before blocking sends with netem.
        with tempfile.TemporaryDirectory(prefix="cedm-limit-") as temp:
            ready = Path(temp) / "ready"
            gate = Path(temp) / "gate"
            script = """import socket,time,sys
from pathlib import Path
count=int(sys.argv[1]); ready=Path(sys.argv[2]); gate=Path(sys.argv[3])
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('198.18.253.2',8000));s.listen(256)
ready.touch()
connections=[s.accept()[0] for _ in range(count)]
gate.touch()
for c in connections:
 c.settimeout(15)
 while c.recv(65536): pass
 c.close()
"""
            server = subprocess.Popen(
                [
                    "ip",
                    "netns",
                    "exec",
                    lab.names[1],
                    sys.executable,
                    "-c",
                    script,
                    str(clients),
                    str(ready),
                    str(gate),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            lab.processes.append(server)
            deadline = time.monotonic() + 10
            while not ready.exists():
                assert server.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
            client_script = """import socket,time,sys
from pathlib import Path
sockets=[socket.create_connection(('198.18.253.2',8000)) for _ in range(int(sys.argv[1]))]
while not Path(sys.argv[2]).exists(): time.sleep(.02)
for s in sockets:
 s.sendall(b'x'*4096);s.shutdown(socket.SHUT_WR)
for s in sockets:
 s.settimeout(15)
 while s.recv(1): pass
 s.close()
"""
            send_gate = Path(temp) / "send"
            client = subprocess.Popen(
                [
                    "ip",
                    "netns",
                    "exec",
                    lab.names[0],
                    sys.executable,
                    "-c",
                    client_script,
                    str(clients),
                    str(send_gate),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            lab.processes.append(client)
            deadline = time.monotonic() + 10
            while not gate.exists():
                assert client.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
            if pause:
                lab.collector.send_signal(signal.SIGSTOP)
            lab.loss(0, 100)
            send_gate.touch()
            time.sleep(2)
            lab.loss(0, 0)
            if pause:
                lab.collector.send_signal(signal.SIGCONT)
            for p in (client, server):
                _, err = p.communicate(timeout=20)
                assert p.returncode == 0, err
            time.sleep(1.5)
            health = [r for r in lab.samples if r["type"] == "health"][-1]
            field = "ring_drops" if pause else "connection_errors"
            assert health[field] > 0, health
            sys.path.insert(0, str(ROOT / "src"))
            from metrics import Windows

            windows = Windows("failure")
            windows.record(lab.samples[0])
            try:
                windows.record(health)
            except ValueError:
                pass
            else:
                raise AssertionError("loss must invalidate epoch")
            print(
                f"PASS: {field}={health[field]}, epoch invalidation required",
                flush=True,
            )
    finally:
        if hasattr(lab, "collector") and lab.collector.poll() is None:
            lab.collector.send_signal(signal.SIGCONT)
        lab.close()
        os.environ.pop("CEDM_TEST_RING_BYTES", None)
        os.environ.pop("CEDM_TEST_CONNECTION_CAPACITY", None)


if __name__ == "__main__":
    assert os.geteuid() == 0
    run_case(4096, 4096, True, 100)
    run_case(8 * 1024 * 1024, 1, False, 3)
