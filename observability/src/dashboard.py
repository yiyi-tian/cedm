#!/usr/bin/env python3
"""Unprivileged loopback dashboard consuming schema v2 JSON Lines on stdin."""

import argparse
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time

RETENTION_NS = 1800 * 1_000_000_000
MAX_CONNECTIONS = 4096
WEB = Path(__file__).resolve().parents[2] / "frontend"


class History:
    def __init__(self):
        self.lock = threading.Lock()
        self.epochs = {}
        self.connections = {}
        self.now = None
        self.unix_now = None
        self.status = "等待采集输入"
        self.connected = True
        self.last_input = time.monotonic()

    def invalidate(self, epoch, reason):
        self.status = reason
        if epoch in self.epochs:
            self.epochs[epoch]["valid"] = False
            self.epochs[epoch]["ended"] = True

    def ingest(self, item):
        if item.get("schema_version") != 2:
            raise ValueError("dashboard requires schema_version=2")
        kind = item["type"]
        epoch = item.get("epoch")
        with self.lock:
            self.last_input = time.monotonic()
            if kind == "epoch":
                self.epochs[epoch] = dict(
                    item, valid=True, ended=False, received_at=time.monotonic()
                )
                self.status = "采集中"
            elif kind == "connection":
                key = (epoch, item["connection_id"])
                if key not in self.connections:
                    self.prune()
                    if len(self.connections) >= MAX_CONNECTIONS:
                        self.invalidate(epoch, "展示连接容量已满，当前周期覆盖不完整")
                        return
                    self.connections[key] = dict(points={})
                self.connections[key].update(item)
            elif kind == "window":
                connection = self.connections.get((epoch, item["connection_id"]))
                if connection:
                    connection["points"][item["index"]] = item
            elif kind == "heartbeat":
                self.unix_now = item["unix_ns"]
                self.now = (
                    item["time_ns"]
                    if self.now is None
                    else max(self.now, item["time_ns"])
                )
                if epoch in self.epochs:
                    self.epochs[epoch]["now"] = item["time_ns"]
                self.prune()
            elif kind == "invalidate":
                self.invalidate(epoch, item["error"])
            elif kind == "end":
                if epoch in self.epochs:
                    self.epochs[epoch]["ended"] = True
                self.status = item.get("reason", "采集结束")
            elif kind == "status":
                self.status = item.get("error", "采集不可用")
            else:
                raise ValueError("unknown schema v2 record")

    def prune(self):
        used = {key[0] for key in self.connections}
        for epoch, data in list(self.epochs.items()):
            if (
                data.get("ended")
                and epoch not in used
                and time.monotonic() - data["received_at"] > 1800
            ):
                del self.epochs[epoch]
        if self.now is None:
            return
        cutoff = (
            self.now + int((time.monotonic() - self.last_input) * 1e9) - RETENTION_NS
        )
        for key, connection in list(self.connections.items()):
            connection["points"] = {
                i: p for i, p in connection["points"].items() if p["end_ns"] > cutoff
            }
            epoch = self.epochs.get(key[0], {})
            end = connection.get("end_ns")
            if end is None and epoch.get("ended"):
                end = epoch.get("now", epoch.get("start_ns", 0))
            if end is not None and end < cutoff:
                del self.connections[key]
        used = {key[0] for key in self.connections}
        for epoch, data in list(self.epochs.items()):
            if (
                data.get("ended")
                and epoch not in used
                and data.get("now", data["start_ns"]) < cutoff
            ):
                del self.epochs[epoch]

    def eof(self, reason="采集输入已断开，历史保留；不补零"):
        with self.lock:
            self.connected = False
            self.status = reason
            for epoch in self.epochs.values():
                epoch["ended"] = True

    def snapshot(self):
        with self.lock:
            self.prune()
            stale = self.connected and time.monotonic() - self.last_input > 5
            series = []
            for (epoch, identifier), connection in self.connections.items():
                item = {k: v for k, v in connection.items() if k != "points"}
                item["id"] = epoch + ":" + identifier
                data = self.epochs.get(epoch, {})
                item["valid"] = data.get("valid", False)
                item["window_seconds"] = data.get("window_seconds", 5)
                item["points"] = [
                    dict(p, valid=p["valid"] and item["valid"])
                    for _, p in sorted(connection["points"].items())
                ]
                series.append(item)
            return dict(
                schema_version=2,
                time_unix_ns=self.unix_now,
                connected=self.connected,
                stale=stale,
                status="采集输入超时，停止补零" if stale else self.status,
                series=copy.deepcopy(series),
            )


def consume(history, stream):
    try:
        for line in stream:
            history.ingest(json.loads(line))
        history.eof()
    except (ValueError, KeyError, TypeError) as error:
        with history.lock:
            for epoch in list(history.epochs):
                history.invalidate(epoch, str(error))
        history.eof("输入格式错误：" + str(error))


def serve(history, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == "/api/snapshot":
                payload = json.dumps(history.snapshot()).encode()
                content_type = "application/json; charset=utf-8"
            elif self.path in ("/", "/app.js", "/style.css"):
                name = "index.html" if self.path == "/" else self.path[1:]
                payload = (WEB / name).read_bytes()
                content_type = {
                    "index.html": "text/html",
                    "app.js": "text/javascript",
                    "style.css": "text/css",
                }[name] + "; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    history = History()
    server = serve(history, args.port)
    threading.Thread(target=consume, args=(history, sys.stdin), daemon=True).start()
    print(f"Dashboard: http://127.0.0.1:{server.server_port}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
