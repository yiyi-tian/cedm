from storage.mysql_storage_base import MySQLStorageBase
from storage.redis_client import RedisClient
import uuid
from datetime import datetime
import json


class EventStorage(MySQLStorageBase):
    TABLE_NAME = "device_events"

    async def init(self):
        await self._create_table_if_not_exists()

    async def _create_table_if_not_exists(self):
        query = f"""
        CREATE TABLE IF NOT EXISTS {self.TABLE_NAME} (
            id INT AUTO_INCREMENT PRIMARY KEY,
            event_id VARCHAR(255),
            device_id VARCHAR(255),
            event_type VARCHAR(100),
            detail TEXT,
            timestamp DATETIME,
            latency_sec FLOAT,
            INDEX idx_device_id (device_id),
            INDEX idx_timestamp (timestamp)
        );
        """
        await self.execute_write(query)

    # =========================
    # 🔧 清洗数据（避免 None 问题）
    # =========================
    def _clean_event(self, event: dict):
        return {
            k: v for k, v in event.items()
            if v is not None
        }

    # =========================
    # 写入（Redis + MySQL）
    # =========================
    async def log(self, device_id, event_type, detail="", latency_sec=None):
        event = {
            "event_id": str(uuid.uuid4()),
            "device_id": device_id,
            "event_type": event_type,
            "detail": detail,
            "timestamp": datetime.now().isoformat(),
            "latency_sec": latency_sec
        }

        clean_event = self._clean_event(event)

        r = RedisClient.get()
        key = f"device:{device_id}:events"

        # ===== 1️⃣ 写 Redis =====
        await r.lpush(key, json.dumps(clean_event))
        await r.ltrim(key, 0, 99)
        await r.expire(key, 3600)  # ✅ 防止缓存永久存在

        # ===== 2️⃣ 写 MySQL =====
        query = f"""
        INSERT INTO {self.TABLE_NAME}
        (event_id, device_id, event_type, detail, timestamp, latency_sec)
        VALUES (%s,%s,%s,%s,%s,%s)
        """

        data = (
            event["event_id"],
            device_id,
            event_type,
            detail,
            datetime.fromisoformat(event["timestamp"]),
            latency_sec
        )

        await self.execute_write(query, data)

    # =========================
    # 查询（优先 Redis）
    # =========================
    async def query_by_device(self, device_id, limit=50):
        r = RedisClient.get()
        key = f"device:{device_id}:events"

        # ===== 1️⃣ 查 Redis =====
        cached = await r.lrange(key, 0, limit - 1)
        if cached:
            return [json.loads(e) for e in cached]

        # ===== 2️⃣ 查 MySQL =====
        query = f"""
        SELECT event_id, device_id, event_type, detail, timestamp, latency_sec
        FROM {self.TABLE_NAME}
        WHERE device_id=%s
        ORDER BY timestamp DESC
        LIMIT %s
        """

        results = await self.execute(query, (device_id, limit), fetchall=True)

        if not results:
            return []

        # ===== 3️⃣ 统一格式（关键）=====
        formatted = []
        for row in results:
            event = {
                "event_id": row["event_id"],
                "device_id": row["device_id"],
                "event_type": row["event_type"],
                "detail": row["detail"],
                "timestamp": row["timestamp"].isoformat() if row["timestamp"] else None,
                "latency_sec": row["latency_sec"]
            }

            event = self._clean_event(event)
            formatted.append(event)

        # ===== 4️⃣ 回填 Redis =====
        for e in reversed(formatted):  # 保证顺序一致
            await r.lpush(key, json.dumps(e))

        await r.ltrim(key, 0, 99)
        await r.expire(key, 3600)

        return formatted

    # =========================
    # 可选：清空某设备事件
    # =========================
    async def clear_device_events(self, device_id):
        r = RedisClient.get()
        key = f"device:{device_id}:events"

        # 删除 Redis
        await r.delete(key)

        # 删除 MySQL
        query = f"DELETE FROM {self.TABLE_NAME} WHERE device_id=%s"
        await self.execute_write(query, (device_id,))