from storage.mysql_storage_base import MySQLStorageBase
from storage.redis_client import RedisClient


class DBStorage(MySQLStorageBase):
    TABLE_NAME = "devices"

    async def init(self):
        await self._create_table_if_not_exists()

    async def _create_table_if_not_exists(self):
        query = f"""
        CREATE TABLE IF NOT EXISTS {self.TABLE_NAME} (
            device_id VARCHAR(255) PRIMARY KEY,
            device_type VARCHAR(255),
            status VARCHAR(50),
            last_heartbeat TEXT,
            created_at TEXT,
            group_id VARCHAR(50),
            secret_key TEXT NOT NULL
        );
        """
        await self.execute_write(query)

    # =========================
    # 🔧 通用：清洗 Redis 数据（核心修复）
    # =========================
    def _clean_cache_data(self, data: dict):
        return {
            k: v for k, v in data.items()
            if v is not None
        }

    # =========================
    # 写入（MySQL + Redis）
    # =========================
    async def save(self, device):
        d = device.to_dict()

        # ===== 1️⃣ 写 MySQL =====
        columns = ", ".join(d.keys())
        placeholders = ", ".join(["%s"] * len(d))

        update_clauses = ", ".join(
            [f"{col}=new.{col}" for col in d.keys() if col not in ("device_id", "secret_key")]
        )

        query = f"""
        INSERT INTO {self.TABLE_NAME} ({columns})
        VALUES ({placeholders}) AS new
        ON DUPLICATE KEY UPDATE {update_clauses};
        """

        await self.execute_write(query, tuple(d.values()))

        # ===== 2️⃣ 写 Redis =====
        r = RedisClient.get()

        cache_data = d.copy()
        cache_data.pop("secret_key", None)  # 不缓存敏感信息

        cache_data = self._clean_cache_data(cache_data)  # ✅ 修复点

        if cache_data:  # 防止空写
            await r.hset(f"device:{d['device_id']}", mapping=cache_data)
            await r.expire(f"device:{d['device_id']}", 3600)  # 可选：1小时过期

    # =========================
    # 查询（优先 Redis）
    # =========================
    async def get(self, device_id):
        r = RedisClient.get()
        key = f"device:{device_id}"

        # ===== 1️⃣ 查 Redis =====
        cached = await r.hgetall(key)
        if cached:
            return cached

        # ===== 2️⃣ 查 MySQL =====
        query = f"SELECT * FROM {self.TABLE_NAME} WHERE device_id=%s"
        result = await self.execute(query, (device_id,), fetchone=True)

        if result:
            result.pop("secret_key", None)

            cache_data = self._clean_cache_data(result)  # ✅ 修复点

            if cache_data:
                await r.hset(key, mapping=cache_data)
                await r.expire(key, 3600)

        return result

    # =========================
    # 列表（仍走 MySQL）
    # =========================
    async def list(self):
        query = f"SELECT * FROM {self.TABLE_NAME}"
        results = await self.execute(query, fetchall=True)

        for r in results:
            r.pop("secret_key", None)

        return results

    # =========================
    # 更新（MySQL + 刷缓存）
    # =========================
    async def update(self, device_id, device_data):
        set_clause = ", ".join([f"{k}=%s" for k in device_data.keys() if k != "device_id"])

        query = f"""
        UPDATE {self.TABLE_NAME}
        SET {set_clause}
        WHERE device_id=%s
        """

        values = [v for k, v in device_data.items() if k != "device_id"]
        values.append(device_id)

        await self.execute_write(query, tuple(values))

        # ===== 刷新 Redis =====
        r = RedisClient.get()
        key = f"device:{device_id}"

        cache_data = device_data.copy()
        cache_data.pop("secret_key", None)

        cache_data = self._clean_cache_data(cache_data)  # ✅ 修复点

        if cache_data:
            await r.hset(key, mapping=cache_data)
            await r.expire(key, 3600)

        return True

    # =========================
    # 删除（MySQL + Redis）
    # =========================
    async def delete(self, device_id):
        query = f"DELETE FROM {self.TABLE_NAME} WHERE device_id=%s"
        await self.execute_write(query, (device_id,))

        # ===== 删除缓存 =====
        r = RedisClient.get()
        await r.delete(f"device:{device_id}")
        await r.srem("online_devices", device_id)

        return True