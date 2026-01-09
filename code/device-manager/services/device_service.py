# services/device_service.py
from models.device import Device
from storage.db_storage import DBStorage
from storage.event_storage import EventStorage
from storage.group_storage import GroupStorage 
from datetime import datetime, timedelta
import uuid

HEARTBEAT_TIMEOUT = 30
event_storage = EventStorage()
group_storage = GroupStorage() 

class DeviceService:
    storage = DBStorage()

    VALID_TRANSITIONS = {
        "OFFLINE": ["ONLINE", "FAULT", "RETIRED"],
        "ONLINE": ["OFFLINE", "FAULT", "RETIRED"],
        "FAULT": ["ONLINE", "OFFLINE", "RETIRED"],
        "RETIRED": []
    }
    
    @classmethod
    def authenticate_device(cls, device_id, secret_key):
       
        # 1. 专门加载包含 secret_key 的设备信息
        d = cls.storage.load_device_with_secret(device_id)
        
        if d:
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
        # load_all() 已在存储层剥离了 secret_key
        return cls.storage.load_all()
    
    @classmethod
    def update_device_metadata(cls, device_id, data):
        # 1. 查找现有设备（需要完整数据用于更新）
        d = cls.storage.load_device_with_secret(device_id)
        
        if d:
            old_info = f"type={d['device_type']}, group={d.get('group_id')}"
            
            # 更新字段
            if "device_type" in data:
                d["device_type"] = data["device_type"]
            
            if "group_id" in data:
                d["group_id"] = data["group_id"]

            # 2. 更新数据库中的单个记录
            cls.storage.update_device(d)
            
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
        # 使用新的 delete_device 方法
        success = cls.storage.delete_device(device_id)
        
        if success:
            event_storage.log(device_id, "DEREGISTER", "Device record removed from system.")
            return {"msg": "device deregistered", "device_id": device_id}
            
        return {"error": "device not found"}

    @classmethod
    def create_group(cls, group_name):
        # 调用 GroupStorage 创建群组
        result = group_storage.create_group(group_name)
        
        if result:
            group_id = result["group_id"]
            event_storage.log("SYSTEM", "GROUP_CREATE", f"id={group_id}, name={group_name}")
            return result
            
        return {"error": "failed to create group, possibly duplicate or DB error"}

    @classmethod
    def list_groups(cls):
        # 调用 GroupStorage 列出群组
        return group_storage.list_groups()

    @classmethod
    def update_group(cls, group_id, new_group_name):
        # 1. 检查群组是否存在并获取旧名称
        old_name = group_storage.get_group_name(group_id)
        if not old_name:
             return {"error": "group not found"}
             
        # 2. 调用 GroupStorage 更新群组
        success = group_storage.update_group(group_id, new_group_name)
        
        if success:
            event_storage.log("SYSTEM", "GROUP_UPDATE", f"id={group_id}, {old_name} -> {new_group_name}")
            return {"msg": "group updated", "group_id": group_id, "group_name": new_group_name}
            
        return {"error": "failed to update group"}

    @classmethod
    def delete_group(cls, group_id):
        # 1. 检查群组是否存在并获取名称
        group_name = group_storage.get_group_name(group_id)
        if not group_name:
            return {"error": "group not found"}
        
        # 2. 清除所有关联设备的 group_id
        all_devices = cls.storage.load_all()
        updated_count = 0
        for d_public in all_devices:
            if d_public.get("group_id") == group_id:
                # 重新加载带有 secret_key 的完整记录
                d_full = cls.storage.load_device_with_secret(d_public["device_id"])
                if d_full:
                    d_full["group_id"] = None
                    cls.storage.update_device(d_full) # 逐条更新
                    updated_count += 1
        
        # 3. 删除群组记录
        success = group_storage.delete_group(group_id)
        
        if success:
            event_storage.log("SYSTEM", "GROUP_DELETE", f"id={group_id}, name={group_name}, devices_updated={updated_count}")
            return {"msg": "group deleted", "group_id": group_id}
            
        return {"error": "failed to delete group record"}
        
    @classmethod
    def heartbeat(cls, device_id, payload):
        
        d = cls.storage.load_device_with_secret(device_id)
        
        if d:
            old_status = d["status"]
            
            now = datetime.now()
            detail_msg = f"{old_status} -> {d['status']}"
            latency = None
            
            # 尝试获取设备发送时间戳，计算单程网络延迟
            client_timestamp = payload.get("timestamp")
            if client_timestamp:
                try:
                    client_send_time = datetime.fromtimestamp(client_timestamp)
                    latency = (now - client_send_time).total_seconds() 
                    
                    detail_msg += f", Latency={latency:.3f}s"
                    
                except Exception as e:
                    detail_msg += f", Latency calculation failed"
                    print(f"⚠️ Latency calculation failed for {device_id}: {e}")

            d["last_heartbeat"] = now.isoformat() 

            if old_status == "OFFLINE":
                new_status = "ONLINE"
            elif old_status in ("ONLINE", "FAULT"):
                new_status = old_status 
            else:
                new_status = old_status

            d["status"] = new_status
            
            cls.storage.update_device(d)

            # 记录心跳事件
            event_storage.log(
                device_id,
                "HEARTBEAT_PING" if payload.get("type") == "PING" else "HEARTBEAT", 
                detail_msg,
                latency_sec=latency
            )

            return {
                "msg": "heartbeat received",
                "device_id": device_id,
                "status": d["status"]
            }

        return {"error": "device not found"}

    @classmethod
    def change_status(cls, device_id, new_status, reason=None):

        d = cls.storage.load_device_with_secret(device_id)

        if d:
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
            # 3. 更新数据库中的单个记录
            cls.storage.update_device(d)

            # 4. 记录事件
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
        查找并返回单个设备信息。不包含 secret_key。
        """
        # load_device_with_secret 返回完整数据，此处需要手动剥离
        d = cls.storage.load_device_with_secret(device_id)
        if d:
            # 返回时，不暴露 secret_key
            d.pop("secret_key", None)
            return d
        return None