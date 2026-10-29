#!/usr/bin/env python3
"""Docker discovery supervisor. stdout is exclusively JSON Lines."""

import argparse
import fcntl
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import platform
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

from metrics import Windows

ROOT = Path(__file__).resolve().parents[1]
STOP = threading.Event()


def emit(**fields):
    print(
        json.dumps(
            dict(
                schema_version=2,
                timestamp=datetime.now(timezone.utc).isoformat(),
                **fields,
            )
        ),
        flush=True,
    )


def check_kernel():
    # This collector deliberately rejects kernels whose event semantics have not been validated.
    if not platform.release().startswith("6.8."):
        raise RuntimeError("collector requires a validated Linux 6.8 kernel")
    if not Path("/sys/kernel/btf/vmlinux").is_file():
        raise RuntimeError("kernel BTF unavailable")
    formats = [
        Path(base) / "events/tcp/tcp_retransmit_skb/format"
        for base in ("/sys/kernel/tracing", "/sys/kernel/debug/tracing")
    ]
    content = None
    for path in formats:
        try:
            content = path.read_text()
            break
        except OSError:
            continue
    if content is None:
        raise RuntimeError("tracepoint format unreadable; run with tracing privileges")
    expected = {
        "skbaddr": (8, 8),
        "skaddr": (16, 8),
        "state": (24, 4),
        "sport": (28, 2),
        "dport": (30, 2),
        "family": (32, 2),
        "saddr": (34, 4),
        "daddr": (38, 4),
    }
    actual = {}
    for declaration, offset, size in re.findall(
        r"field:([^;]+);\s*offset:(\d+);\s*size:(\d+);", content
    ):
        name = declaration.split()[-1].split("[")[0].lstrip("*")
        actual[name] = (int(offset), int(size))
    if "err" in actual or any(actual.get(k) != v for k, v in expected.items()):
        raise RuntimeError("unvalidated retransmit tracepoint layout/semantics")

    state_path = path.parent.parent.parent / "sock/inet_sock_set_state/format"
    state_format = state_path.read_text()
    for name, offset in [
        ("skaddr", 8),
        ("oldstate", 16),
        ("newstate", 20),
        ("protocol", 30),
    ]:
        if not re.search(
            r"field:[^;]*\b" + name + r";\s*offset:" + str(offset) + r";", state_format
        ):
            raise RuntimeError("unvalidated socket state tracepoint layout")


def check_docker_endpoint():
    endpoint = (
        os.environ.get("DOCKER_HOST") if not os.environ.get("DOCKER_CONTEXT") else None
    )
    if not endpoint:
        result = subprocess.run(
            [
                "docker",
                "context",
                "inspect",
                "--format",
                "{{json .Endpoints.docker.Host}}",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        endpoint = json.loads(result.stdout)
    if not isinstance(endpoint, str) or not endpoint.startswith("unix://"):
        raise RuntimeError("collector requires a local Docker Unix socket endpoint")


class Mapping:
    def __init__(self, args, identity, handles):
        self.args = args
        self.identity = identity
        self.handles = handles

    def close(self):
        for handle in self.handles:
            os.close(handle)
        self.handles.clear()


def discover(config):
    result = subprocess.run(
        ["docker", "inspect", config["rps_container"], config["service_container"]],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    containers = json.loads(result.stdout)
    if len(containers) != 2 or any(not c["State"]["Running"] for c in containers):
        raise RuntimeError("both service containers must be running")
    networks = [c["NetworkSettings"]["Networks"] for c in containers]
    common = set(networks[0]) & set(networks[1])
    network = config.get("network")
    if network:
        if network not in common:
            raise RuntimeError("configured network is not shared by both services")
    elif len(common) == 1:
        network = common.pop()
    else:
        raise RuntimeError("configure one shared Docker network explicitly")
    handles = []
    try:
        for c in containers:
            handles.append(os.open(f"/proc/{c['State']['Pid']}/ns/net", os.O_RDONLY))
        namespaces = [os.fstat(fd).st_ino for fd in handles]
        host = os.stat("/proc/1/ns/net").st_ino
        if namespaces[0] == namespaces[1] or host in namespaces:
            raise RuntimeError("separate non-host service network namespaces required")
        addresses = [
            str(ipaddress.IPv4Address(n[network]["IPAddress"])) for n in networks
        ]
        if "0.0.0.0" in addresses:
            raise RuntimeError("service IPv4 address unavailable")
        identity = tuple(
            (c["Id"], c["State"]["Pid"], c["State"]["StartedAt"]) for c in containers
        )
        args = list(
            map(
                str,
                namespaces + addresses + [config["rps_port"], config["service_port"]],
            )
        )
        return Mapping(args, (identity, tuple(args)), handles)
    except BaseException:
        for fd in handles:
            os.close(fd)
        raise


def load_config(path):
    config = json.loads(path.read_text())
    for name in ("rps_container", "service_container"):
        if (
            not isinstance(config.get(name), str)
            or not config[name]
            or config[name].startswith("-")
        ):
            raise ValueError(f"invalid {name}")
    for name in ("rps_port", "service_port"):
        if type(config.get(name)) is not int or not 1 <= config[name] <= 65535:
            raise ValueError(f"invalid {name}")
    if config.get("network") is not None and not isinstance(config["network"], str):
        raise ValueError("network must be a string or null")
    config.setdefault("window_seconds", 5)
    if (
        type(config["window_seconds"]) is not int
        or not 1 <= config["window_seconds"] <= 1800
    ):
        raise ValueError("window_seconds must be an integer from 1 to 1800")
    return config


def read_lines(process, output):
    try:
        for line in process.stdout:
            output.put(json.loads(line), timeout=2)
    except (ValueError, queue.Full):
        process.terminate()
    finally:
        # Supervisor timeout also detects a dead or stalled child.
        try:
            output.put(None, timeout=2)
        except queue.Full:
            pass


def stop_child(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run(config):
    while not STOP.is_set():
        mapping = None
        process = None
        reader = None
        epoch = str(uuid.uuid4())
        try:
            mapping = discover(config)
            discovered_at = datetime.now(timezone.utc).isoformat()
            process = subprocess.Popen(
                [str(ROOT / "build/collector"), *mapping.args],
                stdout=subprocess.PIPE,
                text=True,
            )
            records = queue.Queue(maxsize=16384)
            reader = threading.Thread(
                target=read_lines, args=(process, records), daemon=True
            )
            reader.start()
            windows = Windows(epoch, config.get("window_seconds", 5))
            next_discovery = time.monotonic() + 2
            last_sample = time.monotonic()
            while not STOP.is_set():
                if time.monotonic() >= next_discovery:
                    candidate = discover(config)
                    try:
                        if candidate.identity != mapping.identity:
                            raise RuntimeError(
                                "service mapping changed; starting a new epoch"
                            )
                    finally:
                        candidate.close()
                    discovered_at = datetime.now(timezone.utc).isoformat()
                    next_discovery = time.monotonic() + 2
                try:
                    record = records.get(timeout=0.2)
                except queue.Empty:
                    if time.monotonic() - last_sample > 4:
                        raise RuntimeError("collector sample timeout")
                    continue
                if record is None:
                    raise RuntimeError("collector exited or produced invalid output")
                last_sample = time.monotonic()
                for message in windows.record(record):
                    emit(**message)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            emit(type="invalidate", epoch=epoch, valid=False, error=str(error))
        finally:
            if process:
                if STOP.is_set() and process.poll() is None:
                    process.terminate()
                    deadline = time.monotonic() + 3
                    try:
                        while time.monotonic() < deadline:
                            try:
                                record = records.get(timeout=0.1)
                            except queue.Empty:
                                continue
                            if record is None:
                                break
                            for message in windows.record(record):
                                emit(**message)
                        else:
                            raise RuntimeError("shutdown drain timed out")
                    except (ValueError, RuntimeError) as error:
                        emit(
                            type="invalidate",
                            epoch=epoch,
                            valid=False,
                            error=str(error),
                        )
                stop_child(process)
                if reader:
                    reader.join(timeout=3)
                if STOP.is_set() and process.returncode != 0:
                    emit(
                        type="invalidate",
                        epoch=epoch,
                        valid=False,
                        error="collector shutdown failed",
                    )
                if process.stdout is not None:
                    process.stdout.close()
            if mapping:
                mapping.close()
        if STOP.is_set():
            emit(type="end", epoch=epoch, reason="collector stopped")
        STOP.wait(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config/monitor.json")
    args = parser.parse_args()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: STOP.set())
    lock_fd = None
    try:
        lock_fd = os.open(
            "/run/cedm-tcp-retransmit.lock",
            os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
        )
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError(
                "another monitor owns the host collector lock"
            ) from error
        config = load_config(args.config)
        check_kernel()
        check_docker_endpoint()
        run(config)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        emit(type="status", valid=False, mapping_ready=False, error=str(error))
        return 1
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
