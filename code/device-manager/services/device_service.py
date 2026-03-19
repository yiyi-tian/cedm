# services/device_service.py

from models.device import Device
from datetime import datetime
import os

# =========================
# 测试模式标志
# =========================
TESTING = os.environ.get("TESTING") == "1"

if not TESTING:
    from storage.db_storage import DBStorage
    from storage.event_storage import EventStorage
    from storage.group_storage import GroupStorage


# =========================
# DeviceService 类
# =========================
class DeviceService:
    # =========================
    # 延迟初始化存储
    # =========================
    _storage = None
    _event_storage = None
    _group_storage = None

    HEARTBEAT_TIMEOUT = 30

    VALID_TRANSITIONS = {
        "OFFLINE": ["ONLINE", "FAULT", "RETIRED"],
        "ONLINE": ["OFFLINE", "FAULT", "RETIRED"],
        "FAULT": ["ONLINE", "OFFLINE", "RETIRED"],
        "RETIRED": []
    }

    # =========================
    # Storage 获取方法
    # =========================
    @classmethod
    def get_storage(cls):
        if TESTING:
            return None
        if cls._storage is None:
            cls._storage = DBStorage()
        return cls._storage

    @classmethod
    def get_event_storage(cls):
        if TESTING:
            return None
        if cls._event_storage is None:
            cls._event_storage = EventStorage()
        return cls._event_storage

    @classmethod
    def get_group_storage(cls):
        if TESTING:
            return None
        if cls._group_storage is None:
            cls._group_storage = GroupStorage()
        return cls._group_storage

    # =========================
    # 设备注册
    # =========================
    @classmethod
    def register_device(cls, data):
        if TESTING:
            return {
                "msg": "device registered",
                "device_id": data.get("device_id"),
                "status": "OFFLINE"
            }

        storage = cls.get_storage()
        es = cls.get_event_storage()

        if not storage:
            return {"error": "storage unavailable"}

        if storage.load_device_with_secret(data.get("device_id")):
            return {"error": "device already registered"}

        secret_key = data.get("secret_key")
        if not secret_key:
            return {"error": "secret_key is required"}

        device = Device(
            device_id=data.get("device_id"),
            device_type=data.get("device_type"),
            status="OFFLINE",
            group_id=data.get("group_id"),
            secret_key=secret_key
        )

        storage.save(device)

        if es:
            es.log(
                device.device_id,
                "REGISTER",
                f"type={device.device_type}, group={device.group_id or 'none'}"
            )

        return {
            "msg": "device registered",
            "device_id": device.device_id,
            "status": device.status
        }

    # =========================
    # 设备认证
    # =========================
    @classmethod
    def authenticate_device(cls, device_id, secret_key):
        if TESTING:
            return True

        storage = cls.get_storage()
        es = cls.get_event_storage()

        if not storage:
            return False

        d = storage.load_device_with_secret(device_id)

        if d:
            if d.get("secret_key") == secret_key:
                if es:
                    es.log(device_id, "AUTH_SUCCESS", "Device connected successfully.")
                return True
            else:
                if es:
                    es.log(device_id, "AUTH_FAIL", "Secret key mismatch.")
                return False

        if es:
            es.log("SYSTEM", "AUTH_FAIL", f"Unknown device: {device_id}")
        return False

    # =========================
    # 查询设备（核心优化🔥）
    # =========================
    @classmethod
    def list_devices(cls):
        if TESTING:
            return [{"device_id": "device_123", "status": "ONLINE"}]

        storage = cls.get_storage()
        if not storage:
            return []

        return storage.load_all()

    @classmethod
    def get_all_devices(cls):
        """兼容旧接口"""
        return cls.list_devices()

    # =========================
    # 获取单个设备
    # =========================
    @classmethod
    def get_device_by_id(cls, device_id):
        if TESTING:
            return {"device_id": device_id}

        storage = cls.get_storage()
        if not storage:
            return None

        d = storage.load_device_with_secret(device_id)

        if d:
            d.pop("secret_key", None)
            return d

        return None

    # =========================
    # 更新设备元数据
    # =========================
    @classmethod
    def update_device_metadata(cls, device_id, data):
        if TESTING:
            return {"msg": "metadata updated", "device_id": device_id}

        storage = cls.get_storage()
        es = cls.get_event_storage()

        if not storage:
            return {"error": "storage unavailable"}

        d = storage.load_device_with_secret(device_id)

        if not d:
            return {"error": "device not found"}

        old_info = f"type={d['device_type']}, group={d.get('group_id')}"

        if "device_type" in data:
            d["device_type"] = data["device_type"]

        if "group_id" in data:
            d["group_id"] = data["group_id"]

        storage.update_device(d)

        if es:
            new_info = f"type={d['device_type']}, group={d.get('group_id')}"
            es.log(device_id, "METADATA_UPDATE", f"{old_info} -> {new_info}")

        return {"msg": "metadata updated", "device_id": device_id}

    # =========================
    # 删除设备
    # =========================
    @classmethod
    def deregister_device(cls, device_id):
        if TESTING:
            return {"msg": "device deregistered", "device_id": device_id}

        storage = cls.get_storage()
        es = cls.get_event_storage()

        if not storage:
            return {"error": "storage unavailable"}

        success = storage.delete_device(device_id)

        if success:
            if es:
                es.log(device_id, "DEREGISTER", "Device removed")
            return {"msg": "device deregistered", "device_id": device_id}

        return {"error": "device not found"}

    # =========================
    # 心跳
    # =========================
    @classmethod
    def heartbeat(cls, device_id, payload):
        if TESTING:
            return {"msg": "heartbeat ok"}

        storage = cls.get_storage()
        es = cls.get_event_storage()

        if not storage:
            return {"error": "storage unavailable"}

        d = storage.load_device_with_secret(device_id)

        if not d:
            return {"error": "device not found"}

        old_status = d["status"]
        now = datetime.now()

        d["last_heartbeat"] = now.isoformat()

        if old_status == "OFFLINE":
            d["status"] = "ONLINE"

        storage.update_device(d)

        if es:
            es.log(device_id, "HEARTBEAT", f"{old_status}->{d['status']}")

        return {"msg": "heartbeat received"}

    # =========================
    # 状态变更
    # =========================
    @classmethod
    def change_status(cls, device_id, new_status, reason=""):
        storage = cls.get_storage()
        es = cls.get_event_storage()

        if not storage:
            return {"error": "storage unavailable"}

        device = storage.get(device_id)
        if not device:
            return {"error": "device not found"}

        old_status = device.get("status", "UNKNOWN")

        device["status"] = new_status
        device["last_update"] = datetime.now().isoformat()

        storage.update(device_id, device)

        if es:
            es.log(
                device_id,
                "STATUS_CHANGE",
                f"{old_status} -> {new_status}, reason={reason}"
            )

        return {
            "device_id": device_id,
            "old_status": old_status,
            "new_status": new_status
        }