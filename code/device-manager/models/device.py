from datetime import datetime

class Device:
    # 增加 secret_key 的默认参数
    def __init__(self, device_id, device_type, status="OFFLINE", group_id=None, secret_key=None):
        self.device_id = device_id
        self.device_type = device_type
        self.status = status
        self.last_heartbeat = None
        self.created_at = datetime.now().isoformat()
        self.group_id = group_id
        self.secret_key = secret_key # 新增字段

    def to_dict(self):
        return {
            "device_id": self.device_id,
            "device_type": self.device_type,
            "status": self.status,
            "last_heartbeat": self.last_heartbeat,
            "created_at": self.created_at,
            "group_id": self.group_id,
            "secret_key": self.secret_key # 字典中包含新字段
        }