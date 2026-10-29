#!/usr/bin/env python3
"""Root-only disposable netns tests. Never modifies an existing interface or container."""

import argparse
from collections import Counter
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import resource
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def process_cpu(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def endpoint(args):
    # One persistent TCP connection, several framed messages, binary data in either direction.
    data = b"x" * args.size
    if args.server:
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((args.address, args.port))
        listener.listen(8)
        print("READY", flush=True)
        sock, _ = listener.accept()
    else:
        sock = socket.socket()
        sock.settimeout(45)
        if args.source_port:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", args.source_port))
        sock.connect((args.address, args.port))
    sock.settimeout(45)
    print("CONNECTED", flush=True)
    if args.gate:
        deadline = time.monotonic() + 10
        while not Path(args.gate).exists():
            if time.monotonic() > deadline:
                raise RuntimeError("test gate timed out")
            time.sleep(0.02)
    with sock:
        for _ in range(args.repeat):
            if args.send:
                sock.sendall(data)
            else:
                remaining = args.size
                while remaining:
                    chunk = sock.recv(min(65536, remaining))
                    if not chunk:
                        raise RuntimeError("truncated transfer")
                    assert chunk == b"x" * len(chunk)
                    remaining -= len(chunk)
        sock.shutdown(socket.SHUT_WR)
        while sock.recv(4096):
            pass


class Lab:
    def __init__(self):
        self.tag = "cm" + uuid.uuid4().hex[:7]
        self.bridge = self.tag + "b"
        self.names = [self.tag + name for name in ("r", "s", "c")]
        self.addresses = ["198.18.253.1", "198.18.253.2", "198.18.253.3"]
        self.processes = []
        self.samples = []
        self.source_port = None
        self.tracing = Path("/sys/kernel/tracing/instances") / self.tag

    def setup(self):
        command("ip", "link", "add", self.bridge, "type", "bridge")
        command("ip", "link", "set", self.bridge, "up")
        for i, (ns, ip) in enumerate(zip(self.names, self.addresses)):
            command("ip", "netns", "add", ns)
            host = self.tag + str(i)
            command(
                "ip",
                "link",
                "add",
                host,
                "type",
                "veth",
                "peer",
                "name",
                "eth0",
                "netns",
                ns,
            )
            command("ip", "link", "set", host, "master", self.bridge)
            command("ip", "link", "set", host, "up")
            command("ip", "-n", ns, "link", "set", "lo", "up")
            command("ip", "-n", ns, "addr", "add", ip + "/24", "dev", "eth0")
            command("ip", "-n", ns, "link", "set", "eth0", "up")
        self.tracing.mkdir()
        (self.tracing / "trace_clock").write_text("mono")
        (self.tracing / "buffer_size_kb").write_text("4096")
        (self.tracing / "events/tcp/tcp_retransmit_skb/enable").write_text("1")
        (self.tracing / "tracing_on").write_text("1")

    def start_collector(self):
        nsids = [str(os.stat("/run/netns/" + n).st_ino) for n in self.names[:2]]
        self.collector = subprocess.Popen(
            [
                str(ROOT / "build/collector"),
                *nsids,
                *self.addresses[:2],
                "8001",
                "8000",
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.processes.append(self.collector)

        def read():
            for line in self.collector.stdout:
                self.samples.append(json.loads(line))

        threading.Thread(target=read, daemon=True).start()
        deadline = time.monotonic() + 5
        while not any(r["type"] == "health" for r in self.samples):
            if self.collector.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("collector failed to start")
            time.sleep(0.05)
        # Reference begins only after both hooks are attached and the first health sample arrives.
        (self.tracing / "trace").write_text("")

    def loss(self, ns, percent):
        command(
            "ip",
            "netns",
            "exec",
            self.names[ns],
            "tc",
            "qdisc",
            "replace",
            "dev",
            "eth0",
            "root",
            "netem",
            "loss",
            str(percent) + "%",
        )

    def process(self, ns, server, send, address, port, size, repeat, gate=None):
        args = [
            "ip",
            "netns",
            "exec",
            self.names[ns],
            sys.executable,
            __file__,
            "--endpoint",
            "--address",
            address,
            "--port",
            str(port),
            "--size",
            str(size),
            "--repeat",
            str(repeat),
        ]
        if not server and self.source_port:
            args += ["--source-port", str(self.source_port)]
        if gate:
            args += ["--gate", str(gate)]
        if server:
            args.append("--server")
        if send:
            args.append("--send")
        p = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        self.processes.append(p)
        return p

    def transfer(
        self,
        server,
        client,
        server_sends,
        port,
        size=262144,
        repeat=3,
        fault_sender=None,
    ):
        start = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="cedm-transfer-") as temp:
            gate = Path(temp) / "go" if fault_sender is not None else None
            listener = self.process(
                server,
                True,
                server_sends,
                self.addresses[server],
                port,
                size,
                repeat,
                gate,
            )
            assert listener.stdout.readline().strip() == "READY"
            sender = self.process(
                client,
                False,
                not server_sends,
                self.addresses[server],
                port,
                size,
                repeat,
                gate,
            )
            if gate:
                assert sender.stdout.readline().strip() == "CONNECTED"
                assert listener.stdout.readline().strip() == "CONNECTED"
                self.loss(fault_sender, 100)
                gate.touch()
                time.sleep(1.5)
                self.loss(fault_sender, 0)
            for p in (sender, listener):
                _, error = p.communicate(timeout=60)
                assert p.returncode == 0, error
        return time.monotonic() - start

    def snapshot(self):
        time.sleep(1.3)
        health = [r for r in self.samples if r["type"] == "health"]
        assert health and all(
            not h[k]
            for h in health
            for k in ("read_errors", "ring_drops", "connection_errors")
        )
        counts = [0, 0, 0]
        for record in self.samples:
            if record["type"] == "retransmit":
                counts[record["direction"]] += 1
        return counts

    def reference(self):
        (self.tracing / "tracing_on").write_text("0")
        for stats in (self.tracing / "per_cpu").glob("cpu*/stats"):
            content = stats.read_text()
            for label in ("overrun", "commit overrun", "dropped events"):
                match = re.search(r"^" + label + r":\s*(\d+)", content, re.M)
                if match:
                    assert int(match[1]) == 0, content
        counts = [0, 0, 0]
        handshake = 0
        closing = 0
        self.reference_buckets = Counter()
        origin = next(r["time_ns"] for r in self.samples if r["type"] == "start")
        for line in (self.tracing / "trace").read_text().splitlines():
            if "tcp_retransmit_skb:" not in line:
                continue
            fields = dict(re.findall(r"(\w+)=([^ ]+)", line))
            if (
                fields.get("state") == "TCP_SYN_SENT"
                and fields.get("saddr") == self.addresses[0]
                and fields.get("daddr") == self.addresses[1]
            ):
                handshake += 1
            if fields.get("state") not in (
                "TCP_ESTABLISHED",
                "TCP_FIN_WAIT1",
                "TCP_FIN_WAIT2",
                "TCP_CLOSE_WAIT",
                "TCP_LAST_ACK",
                "TCP_CLOSING",
            ):
                continue
            local, remote = fields.get("saddr"), fields.get("daddr")
            if fields.get("state") != "TCP_ESTABLISHED" and local in self.addresses:
                closing += 1
            matched = True
            if local == self.addresses[0] and fields.get("sport") == "8001":
                counts[0] += 1
            elif (
                local == self.addresses[0]
                and remote == self.addresses[1]
                and fields.get("dport") == "8000"
            ):
                counts[1] += 1
            elif (
                local == self.addresses[1]
                and remote == self.addresses[0]
                and fields.get("sport") == "8000"
            ):
                counts[2] += 1
            else:
                matched = False
            if matched:
                timestamp = re.search(r"(\d+\.\d+): tcp_retransmit_skb:", line).group(1)
                index = (
                    int(Decimal(timestamp) * 1_000_000_000) - origin
                ) // 5_000_000_000
                self.reference_buckets[
                    (local, int(fields["sport"]), remote, int(fields["dport"]), index)
                ] += 1
        self.reference_handshake = handshake
        self.reference_closing = closing
        return counts

    def close(self):
        for process in reversed(self.processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            for stream in (process.stdout, process.stderr):
                if stream:
                    stream.close()
        if self.tracing.exists():
            (self.tracing / "tracing_on").write_text("0")
            (self.tracing / "events/tcp/tcp_retransmit_skb/enable").write_text("0")
            self.tracing.rmdir()
        for ns in self.names:
            subprocess.run(["ip", "netns", "del", ns], capture_output=True)
        subprocess.run(["ip", "link", "del", self.bridge], capture_output=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", action="store_true")
    parser.add_argument("--gate")
    parser.add_argument("--source-port", type=int)
    parser.add_argument("--server", action="store_true")
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--address")
    parser.add_argument("--port", type=int)
    parser.add_argument("--size", type=int)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.endpoint:
        endpoint(args)
        return
    assert os.geteuid() == 0, "run integration tests with tracing/netns privileges"
    sys.path.insert(0, str(ROOT / "src"))
    from monitor import check_kernel

    check_kernel()
    lab = Lab()
    try:
        lab.setup()
        cpu_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        baseline = [
            lab.transfer(1, 0, False, 8000, 4 * 1024 * 1024, 1) for _ in range(3)
        ]
        cpu_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        baseline_cpu = (
            cpu_after.ru_utime
            + cpu_after.ru_stime
            - cpu_before.ru_utime
            - cpu_before.ru_stime
        )
        # Discard reference events from the deliberately unmonitored baseline.
        time.sleep(1)
        (lab.tracing / "trace").write_text("")
        # Establish a connection before attachment, then release its sender after attachment.
        with tempfile.TemporaryDirectory(prefix="cedm-metrics-gate-") as temp:
            gate = Path(temp) / "go"
            listener = lab.process(
                1, True, False, lab.addresses[1], 8000, 262144, 3, gate
            )
            assert listener.stdout.readline().strip() == "READY"
            sender = lab.process(
                0, False, True, lab.addresses[1], 8000, 262144, 3, gate
            )
            assert sender.stdout.readline().strip() == "CONNECTED"
            assert listener.stdout.readline().strip() == "CONNECTED"
            lab.start_collector()
            lab.loss(0, 100)
            gate.touch()
            time.sleep(1.5)
            lab.loss(0, 0)
            for process in (sender, listener):
                _, error = process.communicate(timeout=60)
                assert process.returncode == 0, error
            lab.loss(0, 0)
            assert lab.snapshot()[1] > 0
            print(
                "PASS: connection established before collector attachment", flush=True
            )
        collector_cpu_before = process_cpu(lab.collector.pid)
        cpu_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        enabled = [
            lab.transfer(1, 0, False, 8000, 4 * 1024 * 1024, 1) for _ in range(3)
        ]
        cpu_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        enabled_cpu = (
            cpu_after.ru_utime
            + cpu_after.ru_stime
            - cpu_before.ru_utime
            - cpu_before.ru_stime
        )
        print(
            json.dumps(
                dict(
                    transfer_4mib_seconds=dict(disabled=baseline, enabled=enabled),
                    traffic_process_cpu_seconds=dict(
                        disabled=baseline_cpu, enabled=enabled_cpu
                    ),
                    collector_cpu_seconds=process_cpu(lab.collector.pid)
                    - collector_cpu_before,
                )
            ),
            flush=True,
        )
        before = lab.snapshot()
        for direction, (server, client, server_sends, port, loss_ns) in enumerate(
            [(0, 2, True, 8001, 0), (1, 0, False, 8000, 0), (1, 0, True, 8000, 1)]
        ):
            lab.transfer(server, client, server_sends, port, fault_sender=loss_ns)
            after = lab.snapshot()
            delta = [a - b for a, b in zip(after, before)]
            assert delta[direction] > 0, delta
            assert all(v == 0 for i, v in enumerate(delta) if i != direction), delta
            print(f"PASS: direction={direction} delta={delta}", flush=True)
            before = after
        # Small send fits the kernel queue before shutdown, forcing FIN_WAIT1 while data is lost.
        lab.transfer(1, 0, False, 8000, size=4096, repeat=1, fault_sender=0)
        after = lab.snapshot()
        assert after[1] > before[1] and after[0] == before[0] and after[2] == before[2]
        before = after
        command(
            "ip",
            "netns",
            "exec",
            lab.names[0],
            "sysctl",
            "-qw",
            "net.ipv4.tcp_tw_reuse=1",
        )
        lab.source_port = 41000
        for _ in range(2):
            lab.transfer(1, 0, False, 8000, size=4096, repeat=1, fault_sender=0)
            time.sleep(1.2)
        lab.source_port = None
        before = lab.snapshot()
        reused = [
            r
            for r in lab.samples
            if r["type"] == "retransmit" and r["local_port"] == 41000
        ]
        assert len({r["connection_id"] for r in reused}) == 2, reused
        closed = {r["connection_id"] for r in lab.samples if r["type"] == "close"}
        assert {r["connection_id"] for r in reused} <= closed
        print(
            "PASS: identical TCP tuple reused with distinct lifecycle IDs", flush=True
        )
        # Same service port, wrong peer; then unrelated service port in the RPS namespace.
        lab.transfer(1, 2, True, 8000, fault_sender=1)
        lab.transfer(0, 2, True, 9000, fault_sender=0)
        # Client sends to RPS: this explicitly excluded direction must remain invisible.
        lab.transfer(0, 2, False, 8001, fault_sender=2)
        # RPS-like listening port in another namespace must not become RPS traffic.
        lab.transfer(2, 1, True, 8001, fault_sender=2)
        assert lab.snapshot() == before
        # Drop all SYN-ACKs at the service. RPS SYN retransmits must be excluded.
        listener = lab.process(1, True, False, lab.addresses[1], 8000, 1, 1)
        assert listener.stdout.readline().strip() == "READY"
        lab.loss(1, 100)
        command(
            "ip",
            "netns",
            "exec",
            lab.names[0],
            sys.executable,
            "-c",
            'import socket\ntry: socket.create_connection(("198.18.253.2",8000),timeout=4)\nexcept TimeoutError: pass',
        )
        lab.loss(1, 0)
        listener.terminate()
        listener.wait(timeout=3)
        assert lab.snapshot() == before
        print(
            "PASS: client direction, wrong netns and SYN retransmits excluded",
            flush=True,
        )
        observed = lab.snapshot()
        reference = lab.reference()
        Path("/tmp/cedm-v2-events.json").write_text(json.dumps(lab.samples))
        Path("/tmp/cedm-v2-reference.txt").write_text(
            (lab.tracing / "trace").read_text()
        )
        assert observed == reference, (observed, reference)
        event_buckets = Counter()
        origin = next(r["time_ns"] for r in lab.samples if r["type"] == "start")
        for row in lab.samples:
            if row["type"] == "retransmit":
                key = (
                    row["local_ip"],
                    row["local_port"],
                    row["remote_ip"],
                    row["remote_port"],
                    (row["time_ns"] - origin) // 5_000_000_000,
                )
                event_buckets[key] += 1
        assert event_buckets == lab.reference_buckets, (
            event_buckets,
            lab.reference_buckets,
        )
        print(
            "PASS: fixed windows agree with independent monotonic tracefs timestamps",
            flush=True,
        )
        assert lab.reference_handshake > 0, "test must actually trigger SYN retransmits"
        assert lab.reference_closing > 0, "test must exercise retransmits during close"
        print(
            f"PASS: reference SYN events={lab.reference_handshake}, closing events={lab.reference_closing}",
            flush=True,
        )
        print(
            f"PASS: unrelated traffic excluded; BPF={observed}, tracefs={reference}",
            flush=True,
        )
        from metrics import Windows

        windows = Windows("test", 5)
        points = {}
        for row in lab.samples:
            for output in windows.record(row):
                if output["type"] == "window":
                    points[(output["connection_id"], output["index"])] = output["count"]
        wanted = {}
        for row in lab.samples:
            if row["type"] == "retransmit":
                key = (
                    row["connection_id"],
                    (row["time_ns"] - windows.start) // windows.width,
                )
                wanted[key] = wanted.get(key, 0) + 1
        assert {k: v for k, v in points.items() if v} == wanted
        assert len({k[0] for k in wanted}) >= 5
        print(
            "PASS: per-connection 5-second buckets match captured event timestamps",
            flush=True,
        )

    finally:
        lab.close()


if __name__ == "__main__":
    main()
