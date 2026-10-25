#!/usr/bin/env python3
"""Local comparison; never starts a second RPS while /tmp/rps.pid exists.

Example: python3 tests/benchmark.py --baseline /tmp/baseline/rps
The baseline must be built separately from the pre-migration source.
"""
import argparse
import concurrent.futures
import http.client
import http.server
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time

from test_http_protocol import connect_retry

PID = Path('/tmp/rps.pid')


class Backend(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        payload = b'x' * 1024
        self.send_response(200)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_):
        pass


def snapshot(pid):
    fields = dict(line.split(':', 1) for line in Path(f'/proc/{pid}/status').read_text().splitlines() if ':' in line)
    return {'threads': int(fields['Threads']), 'rss_kib': int(fields['VmRSS'].split()[0])}


def one_request(port):
    started = time.monotonic()
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=8)
    try:
        client.request('GET', '/')
        response = client.getresponse()
        assert response.status == 200 and response.read() == b'x' * 1024
    finally:
        client.close()
    return (time.monotonic() - started) * 1000


def measure(binary, backend_port, args):
    if PID.exists():
        raise RuntimeError('existing PID file; refusing to disturb another RPS')
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        port = reserve.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix='rps-benchmark-') as temp:
        config = Path(temp) / 'rps.conf'
        config.write_text(f'listen_ip = 127.0.0.1\nlisten_port = {port}\nworker_count = 128\n'
                          f'backend_pool_size = 256\nqueue_capacity = 2048\n'
                          f'route1 = / 127.0.0.1 {backend_port}\n')
        with open(Path(temp) / 'run.log', 'w') as logs:
            process = subprocess.Popen([str(binary), 'start', '-c', str(config)], cwd=temp,
                                       stdout=logs, stderr=subprocess.STDOUT)
            idle = []
            try:
                connect_retry(port).close()
                for _ in range(10):
                    one_request(port)
                started = time.monotonic()
                with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
                    latencies = list(pool.map(lambda _: one_request(port), range(args.requests)))
                elapsed = time.monotonic() - started
                short_resources = snapshot(process.pid)
                latencies.sort()
                for _ in range(args.idle):
                    connection = socket.create_connection(('127.0.0.1', port), timeout=8)
                    connection.sendall(b'GET / HTTP/1.1\r\nHost:')
                    idle.append(connection)
                time.sleep(0.5)
                idle_resources = snapshot(process.pid)

                def release():
                    for connection in idle:
                        connection.close()

                timer = threading.Timer(1.5, release)
                timer.start()
                try:
                    slow_latency = one_request(port)
                finally:
                    timer.join()
                return {'binary': str(binary), 'requests': args.requests,
                        'concurrency': args.concurrency, 'body_bytes': 1024,
                        'requests_per_second': round(args.requests / elapsed, 1),
                        'p50_ms': round(latencies[len(latencies) // 2], 2),
                        'p95_ms': round(latencies[int(len(latencies) * .95)], 2),
                        'short_resources': short_resources, 'idle_clients': args.idle,
                        'idle_resources': idle_resources,
                        'request_with_idle_clients_ms': round(slow_latency, 2)}
            finally:
                for connection in idle:
                    connection.close()
                process.terminate()
                process.wait(timeout=10)
                assert process.returncode == 0 and not PID.exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, default=Path(__file__).resolve().parents[1] / 'rps')
    parser.add_argument('--requests', type=int, default=400)
    parser.add_argument('--concurrency', type=int, default=16)
    parser.add_argument('--idle', type=int, default=128)
    args = parser.parse_args()
    if args.requests < 1 or args.concurrency < 1 or args.idle < 0:
        parser.error('requests/concurrency must be positive; idle must be nonnegative')
    backend = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Backend)
    backend.daemon_threads = True
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    try:
        results = [measure(binary.resolve(), backend.server_port, args)
                   for binary in (args.baseline, args.candidate)]
        print(json.dumps(results, indent=2))
    finally:
        backend.shutdown()
        backend.server_close()


if __name__ == '__main__':
    main()
