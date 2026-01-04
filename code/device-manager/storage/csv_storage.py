import csv
import os

class CSVStorage:
    def __init__(self, filename):
        self.filename = filename
        self.fieldnames = [
            "device_id",
            "device_type",
            "status",
            "last_heartbeat",
            "created_at",
            "group_id",
            "secret_key"
        ]

        if not os.path.exists(filename):
            with open(self.filename, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=self.fieldnames)
                writer.writeheader()

    def save(self, device):
        with open(self.filename, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=self.fieldnames)
            writer.writerow(device.to_dict())

    def load_all(self):
        with open(self.filename, "r", newline="") as f:
            reader = csv.DictReader(f)
            return list(reader)

    def save_all(self, devices):
        with open(self.filename, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=self.fieldnames)
            writer.writeheader()
            for d in devices:
                writer.writerow(d)
