"""Per-connection TCP retransmit event counts in fixed, non-overlapping windows."""

DIRECTIONS = ("rps_to_client", "rps_to_service", "service_to_rps")
RETENTION_NS = 1800 * 1_000_000_000
MAX_CONNECTIONS = 4096


class Windows:
    def __init__(self, epoch, seconds=5, limit=MAX_CONNECTIONS):
        if type(seconds) is not int or seconds <= 0:
            raise ValueError("window_seconds must be a positive integer")
        self.epoch = epoch
        self.width = seconds * 1_000_000_000
        self.limit = limit
        self.start: int | None = None
        self.wall: int | None = None
        self.now: int | None = None
        self.connections = {}
        self.dirty = set()

    def record(self, record):
        kind = record["type"]
        time_ns = record["time_ns"]
        if kind == "start":
            if self.start is not None:
                raise ValueError("duplicate epoch start")
            self.start = self.now = time_ns
            self.wall = record["wall_ns"]
            return [
                dict(
                    type="epoch",
                    epoch=self.epoch,
                    start_ns=self.start,
                    wall_ns=self.wall,
                    window_seconds=self.width // 1_000_000_000,
                )
            ]
        if self.start is None or self.now is None or time_ns < self.start:
            raise ValueError("event outside epoch")
        if kind == "health":
            if any(
                record[k] for k in ("read_errors", "ring_drops", "connection_errors")
            ):
                raise ValueError("kernel event loss or connection tracking failure")
            self.now = max(self.now, time_ns)
            return self.flush()
        if kind not in ("retransmit", "close"):
            raise ValueError("unknown collector record")
        if time_ns < self.now - RETENTION_NS:
            raise ValueError("event older than retained history")
        identifier = record["connection_id"]
        if identifier not in self.connections:
            self.prune()
            if len(self.connections) >= self.limit:
                raise ValueError("connection history capacity exceeded")
            self.connections[identifier] = dict(
                metadata={
                    k: record[k]
                    for k in (
                        "connection_id",
                        "netns",
                        "direction",
                        "local_ip",
                        "local_port",
                        "remote_ip",
                        "remote_port",
                    )
                },
                first=None,
                end=None,
                buckets={},
            )
        connection = self.connections[identifier]
        if any(record[key] != value for key, value in connection["metadata"].items()):
            raise ValueError("connection identity changed within epoch")
        if kind == "close":
            if connection["first"] is not None and time_ns < connection["first"]:
                raise ValueError("close predates observed connection")
            connection["end"] = (
                time_ns
                if connection["end"] is None
                else min(time_ns, connection["end"])
            )
        else:
            if connection["end"] is not None and time_ns > connection["end"]:
                raise ValueError("retransmit after observed connection end")
            index = (time_ns - self.start) // self.width
            if connection["first"] is None or time_ns < connection["first"]:
                connection["emitted"] = min(connection.get("emitted", index), index)
            connection["first"] = (
                time_ns
                if connection["first"] is None
                else min(time_ns, connection["first"])
            )
            index = (time_ns - self.start) // self.width
            connection["buckets"][index] = connection["buckets"].get(index, 0) + 1
            self.dirty.add((identifier, index))
        # Metadata can arrive before retransmit events due to cross-CPU scheduling.
        return [self.metadata(connection)] if connection["first"] is not None else []

    def metadata(self, connection):
        return dict(
            type="connection",
            epoch=self.epoch,
            **connection["metadata"],
            first_ns=connection["first"],
            end_ns=connection["end"],
        )

    def prune(self):
        if self.start is None or self.now is None:
            raise ValueError("epoch has not started")
        cutoff = self.now - RETENTION_NS
        oldest = max(0, (cutoff - self.start) // self.width)
        for identifier, connection in list(self.connections.items()):
            if connection["end"] is not None and connection["end"] < cutoff:
                del self.connections[identifier]
                continue
            connection["buckets"] = {
                i: n for i, n in connection["buckets"].items() if i >= oldest
            }
        self.dirty = {
            (c, i) for c, i in self.dirty if c in self.connections and i >= oldest
        }

    def flush(self):
        if self.start is None or self.now is None or self.wall is None:
            raise ValueError("epoch has not started")
        self.prune()
        current = (self.now - self.start) // self.width
        points = set(self.dirty)
        for identifier, connection in self.connections.items():
            if connection["first"] is None:
                continue
            first = (connection["first"] - self.start) // self.width
            last = (
                current
                if connection["end"] is None
                else min(current, (connection["end"] - self.start) // self.width)
            )
            # Fill windows skipped during discovery delays, without inventing pre-observation zeros.
            begin = max(
                first,
                connection.get("emitted", first),
                (self.now - RETENTION_NS - self.start) // self.width,
            )
            points.update((identifier, i) for i in range(begin, last + 1))
            connection["emitted"] = last
        output = []
        for identifier, index in sorted(points):
            connection = self.connections.get(identifier)
            if not connection or connection["first"] is None:
                continue
            begin = self.start + index * self.width
            end = begin + self.width
            observed_end = min(
                end,
                self.now,
                connection["end"] if connection["end"] is not None else self.now,
            )
            output.append(
                dict(
                    type="window",
                    epoch=self.epoch,
                    connection_id=identifier,
                    index=index,
                    start_ns=begin,
                    end_ns=end,
                    start_unix_ns=self.wall + begin - self.start,
                    end_unix_ns=self.wall + end - self.start,
                    # The value is an event count, not events per second.
                    count=connection["buckets"].get(index, 0),
                    count_unit="events",
                    window_seconds=self.width // 1_000_000_000,
                    valid=True,
                    complete=end <= self.now,
                    coverage_start_ns=max(begin, connection["first"]),
                    coverage_end_ns=observed_end,
                )
            )
        self.dirty.clear()
        output.append(
            dict(
                type="heartbeat",
                epoch=self.epoch,
                time_ns=self.now,
                unix_ns=self.wall + self.now - self.start,
            )
        )
        return output
