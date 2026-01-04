from models.device import Device
from storage.csv_storage import CSVStorage
from storage.event_storage import EventStorage
from datetime import datetime, timedelta
import uuid

HEARTBEAT_TIMEOUT = 30
event_storage = EventStorage()

class DeviceService:
    storage = CSVStorage("devices.csv")
    group_storage = {}

    VALID_TRANSITIONS = {
        "OFFLINE": ["ONLINE", "FAULT", "RETIRED"],
        "ONLINE": ["OFFLINE", "FAULT", "RETIRED"],
        "FAULT": ["ONLINE", "OFFLINE", "RETIRED"],
        "RETIRED": []
    }

    # 新增方法：用于 Broker 外部鉴权
    @classmethod
    def authenticate_device(cls, device_id, secret_key):
        """
        供 MQTT Broker 鉴权 API 调用的核心逻辑。
        """
        devices = cls.storage.load_all()
        for d in devices:
            if d["device_id"] == device_id:
                expected_key = d.get("secret_key")
                
                if expected_key == secret_key:
                    # 鉴权成功，记录事件
                    event_storage.log(device_id, "AUTH_SUCCESS", "Device connected successfully.")
                    return True
                else:
                    # 密钥不匹配
                    event_storage.log(device_id, "AUTH_FAIL", "Secret key mismatch.")
                    return False
        
        # 设备 ID 未注册
        event_storage.log("SYSTEM", "AUTH_FAIL", f"Unregistered device ID attempted connection: {device_id}")
        return False

    @classmethod
    def register_device(cls, data):
        devices = cls.storage.load_all()
        if any(d["device_id"] == data.get("device_id") for d in devices):
             return {"error": "device already registered"}
             
        # 必须传入 secret_key
        secret_key = data.get("secret_key")
        if not secret_key:
             return {"error": "secret_key is required for registration"}

        device = Device(
            device_id=data.get("device_id"),
            device_type=data.get("device_type"),
            status="OFFLINE",
            group_id=data.get("group_id"),
            secret_key=secret_key # 存储 secret_key
        )
        cls.storage.save(device)

        event_storage.log(
            device.device_id,
            "REGISTER",
            f"type={device.device_type}, group={device.group_id or 'none'}"
        )

        # 返回时，不暴露 secret_key
        return {"msg": "device registered", "device_id": device.device_id, "status": device.status}

    @classmethod
    def list_devices(cls):
        return cls.storage.load_all()
    
    @classmethod
    def update_device_metadata(cls, device_id, data):
        devices = cls.storage.load_all()
        
        for d in devices:
            if d["device_id"] == device_id:
                old_info = f"type={d['device_type']}, group={d.get('group_id')}"
                
                # 修复 BUG: 检查 'device_type' 键是否存在，而不是检查值是否为真
                if "device_type" in data:
                    d["device_type"] = data["device_type"]
                
                # 修复 BUG: 检查 'group_id' 键是否存在，允许值为 None (即 JSON null)
                if "group_id" in data:
                    d["group_id"] = data["group_id"]

                cls.storage.save_all(devices)
                
                new_info = f"type={d['device_type']}, group={d.get('group_id')}"
                event_storage.log(
                    device_id,
                    "METADATA_UPDATE",
                    f"{old_info} -> {new_info}"
                )
                return {"msg": "metadata updated", "device_id": device_id}
                
        return {"error": "device not found"}

    @classmethod
    def deregister_device(cls, device_id):
        devices = cls.storage.load_all()
        initial_count = len(devices)
        
        # 过滤掉要删除的设备
        devices = [d for d in devices if d["device_id"] != device_id]
        
        if len(devices) < initial_count:
            cls.storage.save_all(devices)
            event_storage.log(device_id, "DEREGISTER", "Device record removed from system.")
            return {"msg": "device deregistered", "device_id": device_id}
            
        return {"error": "device not found"}

    @classmethod
    def create_group(cls, group_name):
        group_id = str(uuid.uuid4())[:8]
        cls.group_storage[group_id] = group_name
        event_storage.log("SYSTEM", "GROUP_CREATE", f"id={group_id}, name={group_name}")
        return {"group_id": group_id, "group_name": group_name}

    @classmethod
    def list_groups(cls):
        return [{"group_id": gid, "group_name": gname} for gid, gname in cls.group_storage.items()]

    @classmethod
    def update_group(cls, group_id, new_group_name):
        if group_id in cls.group_storage:
            old_name = cls.group_storage[group_id]
            cls.group_storage[group_id] = new_group_name
            event_storage.log("SYSTEM", "GROUP_UPDATE", f"id={group_id}, {old_name} -> {new_group_name}")
            return {"msg": "group updated", "group_id": group_id, "group_name": new_group_name}
        return {"error": "group not found"}

    @classmethod
    def delete_group(cls, group_id):
        if group_id in cls.group_storage:
            group_name = cls.group_storage.pop(group_id)
            
            # 清除所有关联设备的 group_id
            devices = cls.storage.load_all()
            for d in devices:
                if d.get("group_id") == group_id:
                    d["group_id"] = None
            cls.storage.save_all(devices)
            
            event_storage.log("SYSTEM", "GROUP_DELETE", f"id={group_id}, name={group_name}")
            return {"msg": "group deleted", "group_id": group_id}
        return {"error": "group not found"}
        
    @classmethod
    def heartbeat(cls, device_id, payload):
        devices = cls.storage.load_all()

        for d in devices:
            if d["device_id"] == device_id:

                old_status = d["status"]
                d["last_heartbeat"] = datetime.now().isoformat()

                # 心跳逻辑：
                # 1. 收到心跳总是更新 last_heartbeat
                # 2. 如果设备是 OFFLINE, 则自动恢复为 ONLINE
                if old_status == "OFFLINE":
                    new_status = "ONLINE"
                elif old_status == "ONLINE" or old_status == "FAULT":
                    # ONLINE 保持 ONLINE
                    # FAULT 不被心跳自动清除，需要显式命令或设备状态报告
                    new_status = old_status
                else:
                    new_status = old_status

                d["status"] = new_status
                cls.storage.save_all(devices)

                # 记录心跳事件
                event_storage.log(
                    device_id,
                    "HEARTBEAT",
                    f"{old_status} -> {d['status']}"
                )

                return {
                    "msg": "heartbeat received",
                    "device_id": device_id,
                    "status": d["status"]
                }

        return {"error": "device not found"}


    @classmethod
    def change_status(cls, device_id, new_status, reason=None):
        devices = cls.storage.load_all()

        for d in devices:
            if d["device_id"] == device_id:
                old_status = d["status"]

                # 1. 检查状态转换的合法性
                if new_status not in cls.VALID_TRANSITIONS.get(old_status, []):
                    return {
                        "error": "Invalid state transition",
                        "device_id": device_id,
                        "current_status": old_status,
                        "attempted_status": new_status,
                        "valid_transitions": cls.VALID_TRANSITIONS.get(old_status, [])
                    }

                # 2. 执行状态转换
                d["status"] = new_status
                cls.storage.save_all(devices)

                # 3. 记录事件
                event_storage.log(
                    device_id,
                    "STATUS_CHANGE",
                    f"{old_status} -> {new_status}" + (f", reason={reason}" if reason else "")
                )
                return {"msg": "status changed", "device_id": device_id, "status": new_status}

        return {"error": "device not found"}


    @classmethod
    def get_all_devices(cls):
        return cls.storage.load_all()

    @classmethod
    def get_device_by_id(cls, device_id):
        """
        查找并返回单个设备信息。
        """
        devices = cls.storage.load_all()
        for d in devices:
            if d["device_id"] == device_id:
                # 为了安全，返回时可以考虑不暴露 secret_key
                # 这里我们返回完整的字典，但调用方要注意处理敏感信息
                return d
        return None