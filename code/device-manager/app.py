import asyncio
import os
import sys
from sanic import Sanic
from sanic.response import json

from routes.device_routes import device_bp, group_bp, test_bp
from services.offline_checker import offline_checker
from services.websocket_service import configure_websocket
from storage.mysql_storage_base import MySQLStorageBase
from storage.redis_client import RedisClient

app = Sanic("DeviceManager")

# =========================
# 1. 注册蓝图 (Blueprints)
# =========================
app.blueprint(device_bp)
app.blueprint(group_bp)
app.blueprint(test_bp)  # 注册测试蓝图

# =========================
# 2. 基础健康检查接口
# =========================
@app.get("/")
async def index(request):
    return json({
        "status": "running",
        "message": "Device Manager API is online",
        "db_connected": app.ctx.db_ready.is_set()
    })

# =========================
# 3. 辅助功能：Redis 清理
# =========================
async def do_redis_cleanup():
    try:
        r = RedisClient.get()
        if not r:
            return
        # 清理实时状态数据，防止残留
        keys = await r.keys("device:*") + await r.keys("lock:*") + await r.keys("ws:*")
        if keys:
            await r.delete(*keys)
            print(f"🧹 Redis cleanup: {len(keys)} keys removed")
    except Exception as e:
        print(f"⚠️ Redis cleanup failed: {e}")

# =========================
# 4. 生命周期：启动前初始化 (Critical)
# =========================
@app.listener("before_server_start")
async def setup(app, loop):
    # 初始化上下文变量
    app.ctx.stop_event = asyncio.Event()
    app.ctx.tasks = []
    app.ctx.ws_clients = set()
    app.ctx.db_ready = asyncio.Event()

    # --- Redis 初始化 ---
    try:
        await RedisClient.init()
        print("✅ Redis connected")
        await do_redis_cleanup()
    except Exception as e:
        print(f"❌ Redis connection failed: {e}")
        sys.exit(1)

    # --- MySQL 初始化 ---
    try:
        print("🔄 Initializing MySQL connection pool...")
        await MySQLStorageBase.init_pool()
        app.ctx.db_ready.set()
        print("✅ MySQL ready")
    except Exception as e:
        print(f"❌ MySQL initialization failed: {e}")
        sys.exit(1)

# =========================
# 5. 生命周期：启动后运行后台任务
# =========================
@app.listener("after_server_start")
async def start_background_tasks(app, loop):
    print("🚀 Starting background tasks...")
    
    # 启动离线检查器
    async def run_offline_checker():
        await app.ctx.db_ready.wait()
        print("📡 Offline checker is now active")
        await offline_checker(app)

    checker_task = asyncio.create_task(run_offline_checker())
    app.ctx.tasks.append(checker_task)
    
    print("✅ WebSocket /ws/connect ready")

# =========================
# 6. 生命周期：关闭前清理
# =========================
@app.listener("before_server_stop")
async def shutdown(app, loop):
    print("🛑 Shutting down server...")
    app.ctx.stop_event.set()

    # 取消所有后台异步任务
    for task in app.ctx.tasks:
        task.cancel()
    
    if app.ctx.tasks:
        await asyncio.gather(*app.ctx.tasks, return_exceptions=True)
    print("✅ Background tasks stopped")

    # 关闭所有活动的 WebSocket 连接
    if hasattr(app.ctx, 'ws_clients'):
        for ws in list(app.ctx.ws_clients):
            try:
                await ws.close(code=1001, reason="Server shutting down")
            except:
                pass
    print("✅ WebSockets closed")

    # Redis 退出清理
    await do_redis_cleanup()
    await RedisClient.close()
    print("✅ Redis connection closed")

    # MySQL 连接池关闭
    try:
        if hasattr(MySQLStorageBase, '_pool') and MySQLStorageBase._pool:
            MySQLStorageBase._pool.close()
            await MySQLStorageBase._pool.wait_closed()
            print("✅ MySQL pool closed")
    except Exception as e:
        print(f"❌ Error during DB pool closure: {e}")

    print("🏁 Shutdown sequence complete")

# =========================
# 7. WebSocket 路由配置
# =========================
configure_websocket(app)

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=8000,
        debug=bool(os.environ.get("DEBUG", True)),
        auto_reload=False
    )