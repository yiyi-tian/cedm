from storage.mysql_storage_base import MySQLStorageBase
from storage.redis_client import RedisClient
import uuid


class GroupStorage(MySQLStorageBase):
    TABLE_NAME = "device_groups"

    async def init(self):
        await self._create_table_if_not_exists()

    async def _create_table_if_not_exists(self):
        query = f"""
        CREATE TABLE IF NOT EXISTS {self.TABLE_NAME} (
            group_id VARCHAR(50) PRIMARY KEY,
            group_name VARCHAR(255)
        );
        """
        await self.execute_write(query)

    # =========================
    # 🔧 清洗数据（防 None）
    # =========================
    def _clean(self, data: dict):
        return {k: v for k, v in data.items() if v is not None}

    # =========================
    # 创建组（DB + Redis）
    # =========================
    async def create_group(self, group_name):
        group_id = str(uuid.uuid4())[:8]

        query = f"""
        INSERT INTO {self.TABLE_NAME}
        VALUES (%s,%s)
        """
        await self.execute_write(query, (group_id, group_name))

        r = RedisClient.get()

        group_data = {
            "group_id": group_id,
            "group_name": group_name
        }

        group_data = self._clean(group_data)

        # 写缓存
        await r.hset(f"group:{group_id}", mapping=group_data)
        await r.expire(f"group:{group_id}", 3600)

        await r.sadd("groups", group_id)

        return group_data

    # =========================
    # 查询（优先 Redis）
    # =========================
    async def list_groups(self):
        r = RedisClient.get()

        group_ids = await r.smembers("groups")

        # ===== 1️⃣ Redis 命中 =====
        if group_ids:
            keys = [f"group:{gid}" for gid in group_ids]

            # 🚀 批量 pipeline（关键优化）
            pipe = r.pipeline()
            for k in keys:
                pipe.hgetall(k)

            results = await pipe.execute()

            return [g for g in results if g]

        # ===== 2️⃣ Redis 没数据 → DB =====
        results = await self.execute(
            f"SELECT group_id, group_name FROM {self.TABLE_NAME}",
            fetchall=True
        )

        if not results:
            return []

        # ===== 3️⃣ 回填 Redis =====
        pipe = r.pipeline()

        for g in results:
            g = self._clean(g)

            pipe.hset(f"group:{g['group_id']}", mapping=g)
            pipe.expire(f"group:{g['group_id']}", 3600)
            pipe.sadd("groups", g["group_id"])

        await pipe.execute()

        return results

    # =========================
    # 更新（DB + Redis）
    # =========================
    async def update_group(self, group_id, new_group_name):
        query = f"""
        UPDATE {self.TABLE_NAME}
        SET group_name=%s
        WHERE group_id=%s
        """
        await self.execute_write(query, (new_group_name, group_id))

        r = RedisClient.get()

        group_data = {
            "group_id": group_id,
            "group_name": new_group_name
        }

        group_data = self._clean(group_data)

        # 覆盖缓存（比局部更新安全）
        await r.hset(f"group:{group_id}", mapping=group_data)
        await r.expire(f"group:{group_id}", 3600)

        return True

    # =========================
    # 删除（DB + Redis + 关系清理）
    # =========================
    async def delete_group(self, group_id):
        query = f"DELETE FROM {self.TABLE_NAME} WHERE group_id=%s"
        await self.execute_write(query, (group_id,))

        r = RedisClient.get()

        pipe = r.pipeline()

        # 删除 group 缓存
        pipe.delete(f"group:{group_id}")
        pipe.srem("groups", group_id)

        # 删除 group 下设备关系
        pipe.delete(f"group:{group_id}:devices")

        await pipe.execute()

        return True