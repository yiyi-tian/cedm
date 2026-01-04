import time
from datetime import datetime
from services.device_service import DeviceService

HEARTBEAT_TIMEOUT = 30  # 秒
CHECK_INTERVAL = 10    # 扫描周期

def offline_checker():

    while True:
        now = datetime.now()

        devices = DeviceService.get_all_devices()

        for d in devices:
            if d["status"] != "ONLINE":
                continue

            last = d.get("last_heartbeat")
            if not last:
                continue

            last_time = datetime.fromisoformat(last)
            delta = (now - last_time).total_seconds()

            if delta > HEARTBEAT_TIMEOUT:
                # 调用 change_status, 这将触发 VALID_TRANSITIONS 检查: ONLINE -> OFFLINE 是合法的
                DeviceService.change_status( 
                    d["device_id"],
                    "OFFLINE",
                    reason="heartbeat timeout"
                )
                print(f"⚠️ Device {d['device_id']} OFFLINE")

        time.sleep(CHECK_INTERVAL)
