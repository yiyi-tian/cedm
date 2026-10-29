#!/usr/bin/env python3
"""Exercise the real collector and supervisor on isolated, injected service discovery."""

import os
import sys
import threading
import time
from unittest.mock import patch

from integration import Lab, ROOT

sys.path.insert(0, str(ROOT / "src"))
import monitor


def main():
    assert os.geteuid() == 0
    monitor.check_kernel()
    lab = Lab()
    rows = []
    monitor.STOP.clear()
    worker = None
    try:
        lab.setup()
        args = [str(os.stat("/run/netns/" + n).st_ino) for n in lab.names[:2]]
        args += lab.addresses[:2] + ["8001", "8000"]
        with patch(
            "monitor.discover", side_effect=lambda _: monitor.Mapping(args, "test", [])
        ), patch("monitor.emit", side_effect=lambda **row: rows.append(row)):
            worker = threading.Thread(target=monitor.run, args=({"window_seconds": 5},))
            worker.start()
            deadline = time.monotonic() + 10
            while not any(r["type"] == "heartbeat" for r in rows):
                assert worker.is_alive() and time.monotonic() < deadline, rows
                time.sleep(0.05)
            lab.transfer(1, 0, False, 8000, size=4096, repeat=1, fault_sender=0)
            monitor.STOP.set()
            worker.join(timeout=10)
            assert not worker.is_alive()
        assert not any(r["type"] == "invalidate" for r in rows), rows
        assert any(r["type"] == "connection" for r in rows)
        assert any(r["type"] == "window" and r["count"] > 0 for r in rows)
        assert rows[-1]["type"] == "end", rows[-1]
        print("PASS: supervisor emits fixed windows and drains collector on shutdown")
    finally:
        monitor.STOP.set()
        if worker:
            worker.join(timeout=10)
        lab.close()
        monitor.STOP.clear()


if __name__ == "__main__":
    main()
