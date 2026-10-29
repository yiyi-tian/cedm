#!/usr/bin/env python3
"""Compare a committed single-reactor baseline against 1/2/4/8 reactor modes.

Records raw repetitions and medians; CPU/context switches are summed across
all proxy threads. This measures the proxy, not the Python client/backend CPU.
"""
import argparse
import concurrent.futures
import http.client
import http.server
import json
import multiprocessing
import os
from pathlib import Path
import socket
import statistics
import subprocess
import tempfile
import threading
import time

PID = Path('/tmp/rps.pid')
ROOT = Path(__file__).resolve().parents[1]
BLOCK = b'x' * 65536


class Backend(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def do_GET(self):
        if self.path == '/ws':
            self.send_response(101)
            self.send_header('Connection', 'Upgrade')
            self.send_header('Upgrade', 'websocket')
            self.end_headers()
            try:
                while True:
                    data = self.connection.recv(65536)
                    if not data:
                        break
                    self.connection.sendall(data)
            except OSError:
                pass
            self.close_connection = True
            return
        payload = BLOCK * 32 if self.path == '/large' else b'x' * 1024
        self.send_response(200)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except OSError:
            pass

    def log_message(self, *_):
        pass


class BackendServer(http.server.ThreadingHTTPServer):
    request_queue_size = 512
    daemon_threads = True


def backend_main(pipe):
    server = BackendServer(('127.0.0.1', 0), Backend)
    pipe.send(server.server_port)
    pipe.close()
    server.serve_forever()


def process_cpu(pid):
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')


def snapshot(pid):
    status = dict(line.split(':', 1) for line in Path(f'/proc/{pid}/status').read_text().splitlines() if ':' in line)
    user_ticks = system_ticks = voluntary = involuntary = 0
    tasks = list(Path(f'/proc/{pid}/task').iterdir())
    for task in tasks:
        fields = (task / 'stat').read_text().rsplit(')', 1)[1].split()
        user_ticks += int(fields[11])
        system_ticks += int(fields[12])
        counters = dict(line.split(':', 1) for line in (task / 'status').read_text().splitlines() if ':' in line)
        voluntary += int(counters['voluntary_ctxt_switches'])
        involuntary += int(counters['nonvoluntary_ctxt_switches'])
    ticks = os.sysconf('SC_CLK_TCK')
    return {'user_s': user_ticks / ticks, 'system_s': system_ticks / ticks,
            'voluntary': voluntary, 'involuntary': involuntary, 'threads': len(tasks),
            'rss_peak_kib': int(status['VmHWM'].split()[0]),
            'fds': len(list(Path(f'/proc/{pid}/fd').iterdir()))}


def http_request(port, path='/'):
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
    try:
        client.request('GET', path)
        response = client.getresponse()
        payload = response.read()
        expected = 2 * 1024 * 1024 if path == '/large' else 1024
        assert response.status == 200 and len(payload) == expected and payload == b'x' * expected
    finally:
        client.close()


def websocket_request(port):
    with socket.create_connection(('127.0.0.1', port), timeout=30) as sock:
        sock.sendall(b'GET /ws HTTP/1.1\r\nHost: test\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n')
        header = b''
        while b'\r\n\r\n' not in header:
            part = sock.recv(4096)
            assert part
            header += part
        assert header.startswith(b'HTTP/1.1 101')
        for _ in range(8):
            sock.sendall(BLOCK)
            received = b''
            while len(received) < len(BLOCK):
                part = sock.recv(len(BLOCK) - len(received))
                assert part
                received += part
            assert received == BLOCK


def run_batch(port, scenario, operations, concurrency):
    cpu_started = time.process_time()
    def operation(_):
        started = time.monotonic()
        if scenario == 'websocket':
            websocket_request(port)
        else:
            http_request(port, '/large' if scenario == 'large' else '/')
        return (time.monotonic() - started) * 1000
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
        latencies = list(executor.map(operation, range(operations)))
    return latencies, time.process_time() - cpu_started


def measure(binary, reactors, scenario, backend_port, backend_pid, args):
    assert not PID.exists(), 'existing RPS PID file'
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        port = reserve.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix='rps-bench-') as temp:
        config = Path(temp) / 'rps.conf'
        config.write_text(f'listen_ip = 127.0.0.1\nlisten_port = {port}\nreactor_threads = {reactors}\n'
                          f'backend_pool_size = 256\nqueue_capacity = 2048\nmax_websocket_connections = 256\n'
                          f'route1 = / 127.0.0.1 {backend_port}\n')
        with open(Path(temp) / 'run.log', 'w') as logs:
            process = subprocess.Popen([str(binary), 'start', '-c', str(config)], cwd=temp, stdout=logs, stderr=subprocess.STDOUT)
            idle = []
            try:
                deadline = time.monotonic() + 15
                while True:
                    try:
                        http_request(port)
                        break
                    except OSError:
                        if time.monotonic() > deadline or process.poll() is not None:
                            raise
                        time.sleep(.02)
                for _ in range(10):
                    http_request(port)
                if scenario == 'slow':
                    for _ in range(128):
                        sock = socket.create_connection(('127.0.0.1', port), timeout=10)
                        sock.sendall(b'GET / HTTP/1.1\r\nHost:')
                        idle.append(sock)
                    time.sleep(.2)
                operations = max(16, args.requests // 8) if scenario in ('large', 'websocket') else args.requests
                before = snapshot(process.pid)
                generator_started = time.process_time()
                backend_started = process_cpu(backend_pid)
                started = time.monotonic()
                latencies = []
                generator_cpu = 0
                with concurrent.futures.ProcessPoolExecutor(max_workers=args.generator_processes) as executor:
                    futures = []
                    for index in range(args.generator_processes):
                        batch = operations // args.generator_processes + (index < operations % args.generator_processes)
                        concurrency = args.concurrency // args.generator_processes + (index < args.concurrency % args.generator_processes)
                        futures.append(executor.submit(run_batch, port, scenario, batch, concurrency))
                    for future in futures:
                        values, cpu = future.result()
                        latencies.extend(values)
                        generator_cpu += cpu
                latencies.sort()
                elapsed = time.monotonic() - started
                after = snapshot(process.pid)
                cpu_user = after['user_s'] - before['user_s']
                cpu_system = after['system_s'] - before['system_s']
                return {'operations': operations, 'errors': 0, 'seconds': elapsed,
                        'operations_per_second': operations / elapsed,
                        'generator_cpu_cores': (generator_cpu + time.process_time() - generator_started) / elapsed,
                        'backend_cpu_cores': (process_cpu(backend_pid) - backend_started) / elapsed,
                        'p50_ms': latencies[int((operations - 1) * .50)],
                        'p95_ms': latencies[int((operations - 1) * .95)],
                        'p99_ms': latencies[int((operations - 1) * .99)],
                        'user_cpu_s': cpu_user, 'system_cpu_s': cpu_system,
                        'cpu_ms_per_operation': (cpu_user + cpu_system) * 1000 / operations,
                        'voluntary_switches': after['voluntary'] - before['voluntary'],
                        'involuntary_switches': after['involuntary'] - before['involuntary'],
                        'threads': after['threads'], 'rss_peak_kib': after['rss_peak_kib'],
                        'fds': after['fds']}
            finally:
                for sock in idle:
                    sock.close()
                process.terminate()
                process.wait(timeout=15)
                assert process.returncode == 0 and not PID.exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, default=ROOT / 'build' / 'rps')
    parser.add_argument('--requests', type=int, default=200)
    parser.add_argument('--concurrency', type=int, default=16)
    parser.add_argument('--generator-processes', type=int, default=2)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.generator_processes <= args.concurrency:
        parser.error('generator-processes must be between 1 and concurrency')
    if min(args.requests, args.concurrency, args.repeats) < 1:
        parser.error('requests, concurrency and repeats must be positive')
    receiver, sender = multiprocessing.Pipe(duplex=False)
    backend = multiprocessing.Process(target=backend_main, args=(sender,), daemon=True)
    backend.start()
    sender.close()
    backend_port = receiver.recv()
    receiver.close()
    samples = []
    variants = [('baseline', args.baseline.resolve(), 1)] + [(f'reactors-{n}', args.candidate.resolve(), n) for n in (1, 2, 4, 8)]
    try:
        # Alternate variants inside repetitions to reduce chronological bias.
        for repetition in range(args.repeats):
            for scenario in ('short', 'large', 'slow', 'websocket'):
                for name, binary, reactors in variants:
                    result = measure(binary, reactors, scenario, backend_port, backend.pid, args)
                    result.update(variant=name, scenario=scenario, repetition=repetition + 1)
                    samples.append(result)
                    print(f'{name} {scenario} repeat={repetition+1}: {result["operations_per_second"]:.1f} op/s', flush=True)
                    args.output.write_text(json.dumps({'samples': samples}, indent=2))
        medians = []
        for scenario in ('short', 'large', 'slow', 'websocket'):
            for name, _, _ in variants:
                group = [sample for sample in samples if sample['scenario'] == scenario and sample['variant'] == name]
                values = {key: statistics.median(sample[key] for sample in group)
                          for key in group[0] if key not in ('variant', 'scenario', 'repetition')}
                medians.append(dict(variant=name, scenario=scenario, **values))
        args.output.write_text(json.dumps({'samples': samples, 'medians': medians,
                                          'concurrency': args.concurrency, 'repeats': args.repeats,
                                          'generator_processes': args.generator_processes}, indent=2))
    finally:
        backend.terminate()
        backend.join(timeout=10)


if __name__ == '__main__':
    main()
