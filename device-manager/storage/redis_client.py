import os
import redis.asyncio as redis

class RedisClient:
    _client = None

    @classmethod
    async def init(cls):
        host = os.environ.get("REDIS_HOST", "localhost")
        port = int(os.environ.get("REDIS_PORT", 6379))
        
        cls._client = redis.Redis(
            host=host,
            port=port,
            decode_responses=True
        )

    @classmethod
    def get(cls):
        """统一获取客户端实例的方法"""
        return cls._client

    @classmethod
    async def close(cls):
        if cls._client:
            await cls._client.close()
            cls._client = None