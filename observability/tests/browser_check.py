#!/usr/bin/env python3
"""Optional browser acceptance test; requires Playwright and its Chromium runtime."""

import sys
from pathlib import Path
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dashboard import History, serve
from metrics import Windows
from playwright.sync_api import sync_playwright


def main():
    history = History()
    window = Windows("browser-example", 5)
    origin = time.monotonic_ns() - 20_000_000_000
    wall = time.time_ns() - 20_000_000_000

    def accept(rows):
        for row in rows:
            history.ingest(dict(schema_version=2, **row))

    accept(window.record(dict(type="start", time_ns=origin, wall_ns=wall)))
    for direction in range(3):
        for connection in range(2):
            for second in ([1, 2, 7, 8, 9, 17] if connection == 0 else [3, 11, 12, 13]):
                accept(
                    window.record(
                        dict(
                            type="retransmit",
                            time_ns=origin + second * 1_000_000_000,
                            connection_id=str(direction * 2 + connection + 1),
                            direction=direction,
                            netns=1,
                            local_ip="192.0.2.1",
                            local_port=8001 + direction,
                            remote_ip="192.0.2." + str(connection + 2),
                            remote_port=42000 + connection,
                        )
                    )
                )
    accept(
        window.record(
            dict(
                type="health",
                time_ns=origin + 20_000_000_000,
                read_errors=0,
                ring_drops=0,
                connection_errors=0,
            )
        )
    )
    server = serve(history, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport=dict(width=1360, height=1100))
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.wait_for_selector("svg.plot circle")
            assert page.locator("svg.plot").count() == 3
            assert page.locator(".legend input:checked").count() == 6
            colors = page.locator(".swatch").evaluate_all(
                "(nodes)=>nodes.map(n=>n.style.background)"
            )
            assert len(set(colors)) == 6, colors
            assert "3 次" in page.locator("svg title").all_text_contents()[1] or any(
                "3 次" in t for t in page.locator("svg title").all_text_contents()
            )
            page.locator(".legend input").first.uncheck()
            assert page.locator(".legend input:checked").count() == 5
            page.locator("#pause").click()
            assert page.locator("#pause").inner_text() == "恢复自动滚动"
            page.locator("#filter").fill("42001")
            assert page.locator(".legend input").count() == 3
            page.locator("#filter").fill("")
            page.locator(".legend input").first.check()
            page.screenshot(path="/tmp/cedm-v2-dashboard.png", full_page=True)
            history.ingest(
                dict(
                    schema_version=2,
                    type="invalidate",
                    epoch="browser-example",
                    error="injected loss",
                )
            )
            page.wait_for_function("document.querySelectorAll('svg circle').length===0")
            assert "已接收至少" in page.locator(".legend").first.inner_text()
            history.eof()
            page.wait_for_function(
                "document.querySelector('#status').textContent.includes('已断开')"
            )
            assert not errors, errors
            browser.close()
        print(
            "PASS: three charts, distinct colors, counts, selection/filter, pause, invalid gaps and disconnect"
        )
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
