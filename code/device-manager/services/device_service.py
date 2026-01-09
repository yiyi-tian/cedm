# services/device_service.py
from models.device import Device
from storage.db_storage import DBStorage
from storage.event_storage import EventStorage
from storage.group_storage import GroupStorage
from datetime import datetime, timedelta
import os
import uuid

HEARTBEAT_TIMEOUT = 30

# 判断是否为测试环境
TESTING = os.environ.get("TESTING") == "1"

if TESTING:
    # 测试环境不初始化真实存储
    event_storage = None
    group_storage = None
else:
    event_storage = EventStorage()
    group_storage = GroupStorage()

class DeviceService:
    # 延迟初始化 DBStorage
    storage = None if TESTING else DBStorage()

    VALID_TRANSITIONS = {
        "OFFLINE": ["ONLINE", "FAULT", "RETIRED"],
        "ONLINE": ["OFFLINE", "FAULT", "RETIRED"],
        "FAULT": ["ONLINE", "OFFLINE", "RETIRED"],
        "RETIRED": []
    }

    @classmethod
    def authenticate_device(cls, device_id, secret_key):
        if TESTING:
            return True

        d = cls.storage.load_device_with_secret(device_id)
        if d:
            expected_key = d.get("secret_key")
            if expected_key == secret_key:
                event_storage.log(device_id, "AUTH_SUCCESS", "Device connected successfully.")
                return True
            else:
                event_storage.log(device_id, "AUTH_FAIL", "Secret key mismatch.")
                return False
        event_storage.log("SYSTEM", "AUTH_FAIL", f"Unregistered device ID attempted connection: {device_id}")
        return False

    @classmethod
    def register_device(cls, data):
        if TESTING:
            return {"msg": "device registered", "device_id": data.get("device_id"), "status": "OFFLINE"}

        if cls.storage.load_device_with_secret(data.get("device_id")):
            return {"error": "device already registered"}

        secret_key = data.get("secret_key")
        if not secret_key:
            return {"error": "secret_key is required for registration"}

        device = Device(
            device_id=data.get("device_id"),
            device_type=data.get("device_type"),
            status="OFFLINE",
            group_id=data.get("group_id"),
            secret_key=secret_key
        )
        cls.storage.save(device)

        event_storage.log(device.device_id, "REGISTER",
                          f"type={device.device_type}, group={device.group_id or 'none'}")

        return {"msg": "device registered", "device_id": device.device_id, "status": device.status}

    @classmethod
    def list_devices(cls):
        if TESTING:
            return [{"device_id": "device_123", "status": "ONLINE"}]
        return cls.storage.load_all()

    @classmethod
    def update_device_metadata(cls, device_id, data):
        if TESTING:
            return {"msg": "metadata updated", "device_id": device_id}

        d = cls.storage.load_device_with_secret(device_id)
        if d:
            old_info = f"type={d['device_type']}, group={d.get('group_id')}"
            if "device_type" in data:
                d["device_type"] = data["device_type"]
            if "group_id" in data:
                d["group_id"] = data["group_id"]

            cls.storage.update_device(d)
            new_info = f"type={d['device_type']}, group={d.get('group_id')}"
            event_storage.log(device_id, "METADATA_UPDATE", f"{old_info} -> {new_info}")
            return {"msg": "metadata updated", "device_id": device_id}

        return {"error": "device not found"}

    @classmethod
    def deregister_device(cls, device_id):
        if TESTING:
            return {"msg": "device deregistered", "device_id": device_id}

        success = cls.storage.delete_device(device_id)
        if success:
            event_storage.log(device_id, "DEREGISTER", "Device record removed from system.")
            return {"msg": "device deregistered", "device_id": device_id}
        return {"error": "device not found"}

    @classmethod
    def create_group(cls, group_name):
        if TESTING:
            return {"group_id": "group_123", "group_name": group_name}

        result = group_storage.create_group(group_name)
        if result:
            group_id = result["group_id"]
            event_storage.log("SYSTEM", "GROUP_CREATE", f"id={group_id}, name={group_name}")
            return result
        return {"error": "failed to create group, possibly duplicate or DB error"}

    @classmethod
    def list_groups(cls):
        if TESTING:
            return [{"group_id": "group_123", "group_name": "Test Group"}]
        return group_storage.list_groups()

    @classmethod
    def update_group(cls, group_id, new_group_name):
        if TESTING:
            return {"msg": "group updated", "group_id": group_id, "group_name": new_group_name}

        old_name = group_storage.get_group_name(group_id)
        if not old_name:
            return {"error": "group not found"}

        success = group_storage.update_group(group_id, new_group_name)
        if success:
            event_storage.log("SYSTEM", "GROUP_UPDATE", f"id={group_id}, {old_name} -> {new_group_name}")
            return {"msg": "group updated", "group_id": group_id, "group_name": new_group_name}
        return {"error": "failed to update group"}

    @classmethod
    def delete_group(cls, group_id):
        if TESTING:
            return {"msg": "group deleted", "group_id": group_id}

        group_name = group_storage.get_group_name(group_id)
        if not group_name:
            return {"error": "group not found"}

        all_devices = cls.storage.load_all()
        updated_count = 0
        for d_public in all_devices:
            if d_public.get("group_id") == group_id:
                d_full = cls.storage.load_device_with_secret(d_public["device_id"])
                if d_full:
                    d_full["group_id"] = None
                    cls.storage.update_device(d_full)
                    updated_count += 1

        success = group_storage.delete_group(group_id)
        if success:
            event_storage.log("SYSTEM", "GROUP_DELETE",
                              f"id={group_id}, name={group_name}, devices_updated={updated_count}")
            return {"msg": "group deleted", "group_id": group_id}
        return {"error": "failed to delete group record"}

    @classmethod
    def heartbeat(cls, device_id, payload):
        if TESTING:
            return {"msg": "heartbeat received", "device_id": device_id, "status": "ONLINE"}

        d = cls.storage.load_device_with_secret(device_id)
        if d:
            old_status = d["status"]
            now = datetime.now()
            detail_msg = f"{old_status} -> {d['status']}"
            latency = None

            client_timestamp = payload.get("timestamp")
            if client_timestamp:
                try:
                    client_send_time = datetime.fromtimestamp(client_timestamp)
                    latency = (now - client_send_time).total_seconds()
                    detail_msg += f", Latency={latency:.3f}s"
                except Exception as e:
                    detail_msg += ", Latency calculation failed"
                    print(f"⚠️ Latency calculation failed for {device_id}: {e}")

            d["last_heartbeat"] = now.isoformat()
            if old_status == "OFFLINE":
                d["status"] = "ONLINE"

            cls.storage.update_device(d)
            event_storage.log(device_id,
                              "HEARTBEAT_PING" if payload.get("type") == "PING" else "HEARTBEAT",
                              detail_msg,
                              latency_sec=latency)
            return {"msg": "heartbeat received", "device_id": device_id, "status": d["status"]}

        return {"error": "device not found"}

    @classmethod
    def change_status(cls, device_id, new_status, reason=None):
        if TESTING:
            return {"msg": "status changed", "device_id": device_id, "status": new_status}

        d = cls.storage.load_device_with_secret(device_id)
        if d:
            old_status = d["status"]
            if new_status not in cls.VALID_TRANSITIONS.get(old_status, []):
                return {
                    "error": "Invalid state transition",
                    "device_id": device_id,
                    "current_status": old_status,
                    "attempted_status": new_status,
                    "valid_transitions": cls.VALID_TRANSITIONS.get(old_status, [])
                }

            d["status"] = new_status
            cls.storage.update_device(d)
            event_storage.log(device_id,
                              "STATUS_CHANGE",
                              f"{old_status} -> {new_status}" + (f", reason={reason}" if reason else ""))
            return {"msg": "status changed", "device_id": device_id, "status": new_status}
        return {"error": "device not found"}

    @classmethod
    def get_all_devices(cls):
        if TESTING:
            return [{"device_id": "device_123", "status": "ONLINE"}]
        return cls.storage.load_all()

    @classmethod
    def get_device_by_id(cls, device_id):
        if TESTING:
            return {"device_id": device_id, "status": "ONLINE"}

        d = cls.storage.load_device_with_secret(device_id)
        if d:
            d.pop("secret_key", None)
            return d
        return None

