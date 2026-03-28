import os
import asyncio
import aiomysql
import pymysql  # 用于捕获具体的错误类型

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "mysql"),
    "port": 3306,
    "user": os.environ.get("DB_USER", "cheese"),
    "password": os.environ.get("DB_PASSWORD", "12345"),
    "db": os.environ.get("DB_NAME", "device_manager_db"),
    "autocommit": True,  # 💡 建议读操作默认开启 autocommit，减少事务锁定
    "charset": "utf8mb4"
}

class MySQLStorageBase:
    _pool = None

    @classmethod
    async def init_pool(cls, retries=10, delay=3):
        if cls._pool:
            return
        for i in range(retries):
            try:
                print(f"🔄 尝试连接 MySQL... ({i+1}/{retries})")
                cls._pool = await aiomysql.create_pool(
                    minsize=5,
                    maxsize=20,
                    pool_recycle=3600,
                    connect_timeout=5,
                    **DB_CONFIG
                )
                print("✅ MySQL connection pool created")
                return
            except Exception as e:
                print(f"❌ MySQL连接失败: {e}")
                if i == retries - 1: raise
                await asyncio.sleep(delay)

    @classmethod
    async def get_pool(cls):
        if cls._pool is None:
            await cls.init_pool()
        return cls._pool

    # =========================
    # 核心修复：带重试机制的查询
    # =========================
    async def execute(self, query, args=None, fetchone=False, fetchall=False):
        pool = await self.get_pool()
        
        for attempt in range(3): # 最多尝试 3 次
            try:
                async with pool.acquire() as conn:
                    # 💡 关键修复：确保读操作前连接是干净的
                    await conn.ping(reconnect=True)
                    
                    async with conn.cursor(aiomysql.DictCursor) as cur:
                        try:
                            await cur.execute(query, args)
                            if fetchone: return await cur.fetchone()
                            if fetchall: return await cur.fetchall()
                            return None
                        except Exception as e:
                            # 捕获 1412 错误
                            if "1412" in str(e):
                                print(f"⚠️ Table definition changed (1412). Retrying {attempt+1}/3...")
                                await conn.rollback() # 显式回滚损坏的事务
                                await asyncio.sleep(0.2)
                                continue # 跳到下一次循环重试
                            raise e

            except Exception as e:
                if attempt == 2: # 最后一次尝试也失败了
                    print("❌ MySQL READ ERROR FINAL")
                    print(f"SQL: {query} | ERROR: {e}")
                    raise
        return []

    # =========================
    # 写操作：确保提交并处理 1412
    # =========================
    async def execute_write(self, query, args=None):
        pool = await self.get_pool()
        for attempt in range(3):
            try:
                async with pool.acquire() as conn:
                    async with conn.cursor() as cur:
                        try:
                            await cur.execute(query, args)
                            await conn.commit()
                            return cur.rowcount
                        except Exception as e:
                            if "1412" in str(e):
                                await conn.rollback()
                                continue
                            raise e
            except Exception as e:
                if attempt == 2: raise