import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from metrics import Windows
from monitor import discover
from dashboard import History

N = 1_000_000_000


def event(t, identifier="1", kind="retransmit"):
    return dict(
        type=kind,
        time_ns=int(t * N),
        connection_id=identifier,
        direction=0,
        netns=1,
        local_ip="192.0.2.1",
        local_port=8001,
        remote_ip="192.0.2.2",
        remote_port=1234,
    )


def health(t, **errors):
    return dict(
        type="health",
        time_ns=int(t * N),
        read_errors=errors.get("read_errors", 0),
        ring_drops=errors.get("ring_drops", 0),
        connection_errors=errors.get("connection_errors", 0),
    )


class WindowTests(unittest.TestCase):
    def setup_windows(self, seconds=5, limit=4096):
        windows = Windows("epoch", seconds, limit)
        windows.record(dict(type="start", time_ns=0, wall_ns=100 * N))
        return windows

    def points(self, windows, t):
        return [r for r in windows.record(health(t)) if r["type"] == "window"]

    def test_operations_before_start_are_rejected(self):
        windows = Windows("epoch")
        for operation in (windows.prune, windows.flush):
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(ValueError, "epoch has not started"):
                    operation()
        with self.assertRaisesRegex(ValueError, "event outside epoch"):
            windows.record(health(0))

    def test_boundaries_and_count_not_rate(self):
        w = self.setup_windows()
        w.record(event(4.999))
        w.record(event(5))
        w.record(event(5.1))
        points = self.points(w, 10)
        self.assertEqual(
            [(p["index"], p["count"]) for p in points], [(0, 1), (1, 2), (2, 0)]
        )
        self.assertTrue(points[1]["complete"])
        self.assertFalse(points[2]["complete"])

    def test_each_connection_counts_events_without_duration_normalization(self):
        for seconds in (5, 10):
            with self.subTest(window_seconds=seconds):
                windows = self.setup_windows(seconds)
                for timestamp in (1, 2, 3):
                    windows.record(event(timestamp, "a"))
                windows.record(event(2, "b"))
                # Polling frequency must not change the event-time counts.
                self.points(windows, 4)
                points = self.points(windows, seconds)
                completed = [point for point in points if point["index"] == 0]
                self.assertEqual(
                    {point["connection_id"]: point["count"] for point in completed},
                    {"a": 3, "b": 1},
                )
                for point in completed:
                    self.assertIs(type(point["count"]), int)
                    self.assertEqual(point["count_unit"], "events")
                    self.assertEqual(point["window_seconds"], seconds)
                    self.assertEqual(point["end_ns"] - point["start_ns"], seconds * N)
                    self.assertTrue(point["complete"])
                history = History()
                epoch = dict(type="epoch", epoch="epoch", start_ns=0,
                             wall_ns=100 * N, window_seconds=seconds)
                history.ingest(dict(schema_version=2, **epoch))
                for connection in windows.connections.values():
                    history.ingest(dict(schema_version=2, **windows.metadata(connection)))
                for point in points:
                    history.ingest(dict(schema_version=2, **point))
                self.assertEqual(
                    {series["connection_id"]: series["points"][0]["count"]
                     for series in history.snapshot()["series"]},
                    {"a": 3, "b": 1},
                )

    def test_first_observation_and_close(self):
        w = self.setup_windows()
        w.record(event(12))
        w.record(event(16, kind="close"))
        points = self.points(w, 25)
        self.assertEqual([(p["index"], p["count"]) for p in points], [(2, 1), (3, 0)])
        self.assertEqual(points[0]["coverage_start_ns"], 12 * N)
        self.assertEqual(points[-1]["coverage_end_ns"], 16 * N)

    def test_late_event_updates_previous_window(self):
        w = self.setup_windows()
        w.record(event(1))
        self.points(w, 15)
        w.record(event(2))
        points = self.points(w, 16)
        self.assertEqual(next(p["count"] for p in points if p["index"] == 0), 2)

    def test_late_first_event_backfills_intermediate_zero_windows(self):
        w = self.setup_windows()
        w.record(event(12))
        self.points(w, 20)
        w.record(event(1))
        points = self.points(w, 21)
        self.assertEqual(
            [(p["index"], p["count"]) for p in points[:3]], [(0, 1), (1, 0), (2, 1)]
        )

    def test_event_after_close_invalidates_identity(self):
        w = self.setup_windows()
        w.record(event(1))
        w.record(event(2, kind="close"))
        with self.assertRaises(ValueError):
            w.record(event(3))

    def test_close_arrives_before_event(self):
        w = self.setup_windows()
        w.record(event(8, kind="close"))
        w.record(event(2))
        self.assertEqual(len(self.points(w, 20)), 2)

    def test_tuple_reuse_keeps_separate_ids(self):
        w = self.setup_windows()
        w.record(event(1))
        w.record(event(2, kind="close"))
        w.record(event(3, "2"))
        self.assertEqual({p["connection_id"] for p in self.points(w, 5)}, {"1", "2"})

    def test_other_width_and_empty_history(self):
        w = self.setup_windows(2)
        self.assertEqual(self.points(w, 6), [])
        w.record(event(6))
        self.assertEqual(self.points(w, 8)[0]["index"], 3)

    def test_losses_are_errors_not_zero(self):
        for field in ("read_errors", "ring_drops", "connection_errors"):
            w = self.setup_windows()
            with self.assertRaises(ValueError):
                w.record(health(1, **{field: 1}))

    def test_capacity_and_expiry(self):
        w = self.setup_windows(limit=1)
        w.record(event(1))
        w.record(event(2, kind="close"))
        with self.assertRaises(ValueError):
            w.record(event(3, "2"))
        self.points(w, 1810)
        w.record(event(1811, "2"))
        self.assertEqual(set(w.connections), {"2"})
        with self.assertRaises(ValueError):
            w.record(event(1, "3"))


class HistoryTests(unittest.TestCase):
    def test_invalidation_and_eof(self):
        h = History()
        w = Windows("x")

        def accept(rows):
            for row in rows:
                h.ingest(dict(schema_version=2, **row))

        accept(w.record(dict(type="start", time_ns=0, wall_ns=100 * N)))
        accept(w.record(event(1)))
        accept(w.record(health(6)))
        self.assertEqual(h.snapshot()["series"][0]["points"][0]["count"], 1)
        h.ingest(dict(schema_version=2, type="invalidate", epoch="x", error="loss"))
        self.assertTrue(
            all(not p["valid"] for p in h.snapshot()["series"][0]["points"])
        )
        h.eof()
        self.assertFalse(h.snapshot()["connected"])

    def test_old_schema_rejected(self):
        with self.assertRaises(ValueError):
            History().ingest(dict(type="sample"))


class MappingTests(unittest.TestCase):
    def containers(self, generation=1):
        return [
            dict(
                Id=f"{name}-{generation}",
                State=dict(Running=True, Pid=pid, StartedAt=str(generation)),
                NetworkSettings=dict(Networks={"lab": {"IPAddress": ip}}),
            )
            for name, pid, ip in [
                ("rps", 100, "198.18.0.1"),
                ("app", 200, "198.18.0.2"),
            ]
        ]

    def mapping(self, containers, ns=(10, 20)):
        import json
        from types import SimpleNamespace

        config = dict(
            rps_container="rps",
            service_container="app",
            rps_port=8001,
            service_port=8000,
        )
        with patch(
            "monitor.subprocess.run",
            return_value=SimpleNamespace(stdout=json.dumps(containers)),
        ), patch("monitor.os.open", side_effect=[100, 200]), patch(
            "monitor.os.fstat", side_effect=[SimpleNamespace(st_ino=n) for n in ns]
        ), patch(
            "monitor.os.stat", return_value=SimpleNamespace(st_ino=1)
        ), patch(
            "monitor.os.close"
        ) as close:
            mapping = discover(config)
            mapping.close()
            self.assertEqual(close.call_count, 2)
            return mapping

    def test_rebuild_changes_identity(self):
        first = self.mapping(self.containers())
        second = self.mapping(self.containers(2))
        self.assertNotEqual(first.identity, second.identity)
        self.assertEqual(
            first.args, ["10", "20", "198.18.0.1", "198.18.0.2", "8001", "8000"]
        )

    def test_shared_namespace_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "separate"):
            self.mapping(self.containers(), (10, 10))

    def test_host_namespace_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "separate"):
            self.mapping(self.containers(), (1, 20))

    def test_ambiguous_network_rejected(self):
        containers = self.containers()
        for c in containers:
            c["NetworkSettings"]["Networks"]["other"] = {"IPAddress": "192.0.2.1"}
        with self.assertRaisesRegex(RuntimeError, "explicitly"):
            self.mapping(containers)


if __name__ == "__main__":
    unittest.main()
