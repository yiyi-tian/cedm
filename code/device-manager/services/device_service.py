import json
import os
import asyncio
from datetime import datetime
from models.device import Device
from storage.redis_client import RedisClient

try:
    from storage.db_storage import DBStorage
    from storage.event_storage import EventStorage
    from storage.group_storage import GroupStorage
except ImportError:
    DBStorage = EventStorage = GroupStorage = None


class DeviceService:
    _storage = None
    _event_storage = None
    _group_storage = None

    HEARTBEAT_TTL = 30

    _init_lock = asyncio.Lock()

    @classmethod
    async def get_storage(cls):
        async with cls._init_lock:
            if cls._storage is None and DBStorage:
                cls._storage = DBStorage()
                await cls._storage.init()
            return cls._storage

    @classmethod
    async def get_event_storage(cls):
        async with cls._init_lock:
            if cls._event_storage is None and EventStorage:
                cls._event_storage = EventStorage()
                await cls._event_storage.init()
            return cls._event_storage

    @classmethod
    async def get_group_storage(cls):
        async with cls._init_lock:
            if cls._group_storage is None and GroupStorage:
                cls._group_storage = GroupStorage()
                await cls._group_storage.init()
            return cls._group_storage

    # =========================
    # 🔥 新增：只查数据库（AUTH专用）
    # =========================
    @classmethod
    async def get_device_by_id_db(cls, device_id):
        storage = await cls.get_storage()
        return await storage.execute(
            "SELECT * FROM devices WHERE device_id=%s",
            (device_id,),
            fetchone=True
        )

    # =========================
    # 注册
    # =========================
    @classmethod
    async def register_device(cls, data):
        storage = await cls.get_storage()
        es = await cls.get_event_storage()
        r = RedisClient.get()

        device_id = data.get("device_id")
        if not device_id:
            return {"error": "device_id required"}

        if await storage.get(device_id):
            return {"error": "device already registered"}

        secret_key = data.get("secret_key")
        if not secret_key:
            return {"error": "secret_key required"}

        device = Device(
            device_id=device_id,
            device_type=data.get("device_type"),
            status="OFFLINE",
            group_id=data.get("group_id"),
            secret_key=secret_key
        )

        await storage.save(device)

        if device.group_id:
            await r.sadd(f"group:{device.group_id}:devices", device_id)

        if es:
            await es.log(device_id, "REGISTER", "Device created")

        return {"msg": "device registered", "device_id": device_id}

    # =========================
    # 🔥 AUTH（重大修复）
    # =========================
    @classmethod
    async def authenticate_device(cls, device_id, secret_key):
        es = await cls.get_event_storage()

        try:
            # ❗🔥 只查 MySQL，不走 Redis
            d = await cls.get_device_by_id_db(device_id)

            if not d:
                if es: await es.log(device_id, "AUTH_FAIL", "not found")
                return False

            if d.get("secret_key") != secret_key:
                if es: await es.log(device_id, "AUTH_FAIL", "wrong key")
                return False

            if es: await es.log(device_id, "AUTH_SUCCESS", "")

            return True

        except Exception as e:
            print(f"⚠️ Auth query error: {e}")
            return False

    # =========================
    # 更新元数据
    # =========================
    @classmethod
    async def update_device_metadata(cls, device_id, data):
        storage = await cls.get_storage()
        es = await cls.get_event_storage()
        r = RedisClient.get()

        d = await storage.get(device_id)
        if not d:
            return {"error": "device not found"}

        old_group = d.get("group_id")

        if "device_type" in data:
            d["device_type"] = data["device_type"]
        if "group_id" in data:
            d["group_id"] = data["group_id"]

        await storage.update(device_id, d)

        if "group_id" in data:
            new_group = data["group_id"]
            if old_group:
                await r.srem(f"group:{old_group}:devices", device_id)
            if new_group:
                await r.sadd(f"group:{new_group}:devices", device_id)

        if es:
            await es.log(device_id, "METADATA_UPDATE", "updated")

        return {"msg": "metadata updated"}

    # =========================
    # 删除设备
    # =========================
    @classmethod
    async def deregister_device(cls, device_id):
        storage = await cls.get_storage()
        es = await cls.get_event_storage()
        r = RedisClient.get()

        d = await storage.get(device_id)
        if not d:
            return {"error": "device not found"}

        await storage.delete(device_id)

        # 🔥 强制清理缓存（避免复活）
        await r.delete(f"device:{device_id}")
        await r.delete(f"device:{device_id}:heartbeat")
        await r.srem("online_devices", device_id)

        if d.get("group_id"):
            await r.srem(f"group:{d['group_id']}:devices", device_id)

        if es:
            await es.log(device_id, "DEREGISTER", "removed")

        return {"msg": "device removed"}

    # =========================
    # 心跳
    # =========================
    @classmethod
    async def heartbeat(cls, device_id, payload):
        storage = await cls.get_storage()
        es = await cls.get_event_storage()
        r = RedisClient.get()

        d = await storage.get(device_id)
        if not d:
            return {"error": "device not found"}

        now = datetime.now().isoformat()

        await r.set(f"device:{device_id}:heartbeat", now, ex=cls.HEARTBEAT_TTL)
        await r.sadd("online_devices", device_id)

        if d.get("status") == "OFFLINE":
            d["status"] = "ONLINE"
            d["last_heartbeat"] = now
            await storage.update(device_id, d)

            # 🔥 同步缓存
            await r.hset(f"device:{device_id}", mapping={
                "status": "ONLINE",
                "last_heartbeat": now
            })

            if es:
                await es.log(device_id, "ONLINE", "heartbeat")

        return {"msg": "heartbeat ok"}

    # =========================
    # 状态变更
    # =========================
    @classmethod
    async def change_status(cls, device_id, new_status, reason=""):
        storage = await cls.get_storage()
        es = await cls.get_event_storage()
        r = RedisClient.get()

        d = await storage.get(device_id)
        if not d:
            return {"error": "device not found"}

        old = d.get("status")
        d["status"] = new_status
        await storage.update(device_id, d)

        # 🔥 同步缓存
        await r.hset(f"device:{device_id}", mapping={
            "status": new_status
        })

        if new_status == "OFFLINE":
            await r.srem("online_devices", device_id)

        if es:
            await es.log(device_id, "STATUS_CHANGE", f"{old}->{new_status} ({reason})")

        return {"msg": "status updated"}

    # =========================
    # 查询
    # =========================
    @classmethod
    async def list_devices(cls):
        storage = await cls.get_storage()
        return await storage.list()

    @classmethod
    async def get_device_by_id(cls, device_id):
        storage = await cls.get_storage()
        d = await storage.get(device_id)
        if d:
            d.pop("secret_key", None)
        return d