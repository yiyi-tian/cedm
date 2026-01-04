import csv
import os
import uuid
from datetime import datetime

class EventStorage:
    def __init__(self, filename="device_events.csv"):
        self.filename = filename
        self.fieldnames = [
            "event_id",
            "device_id",
            "event_type",
            "detail",
            "timestamp"
        ]

        if not os.path.exists(self.filename):
            with open(self.filename, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=self.fieldnames)
                writer.writeheader()

    def log(self, device_id, event_type, detail=""):
        with open(self.filename, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=self.fieldnames)
            writer.writerow({
                "event_id": str(uuid.uuid4()),
                "device_id": device_id,
                "event_type": event_type,
                "detail": detail,
                "timestamp": datetime.now().isoformat()
            })

    def query_by_device(self, device_id):
        with open(self.filename, "r", newline="") as f:
            reader = csv.DictReader(f)
            return [r for r in reader if r["device_id"] == device_id]

