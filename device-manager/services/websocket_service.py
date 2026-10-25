import json
import uuid
import asyncio
from datetime import datetime

from sanic import Sanic
from services.device_service import DeviceService
from storage.redis_client import RedisClient


# =========================
# 发布命令（支持分布式）
# =========================
async def publish_command(app, device_id, command_type, value):
    conn = app.ctx.ws_connections.get(device_id)
    es = await DeviceService.get_event_storage()

    command_id = str(uuid.uuid4())[:8]

    payload = {
        "type": "COMMAND",
        "command_id": command_id,
        "command_type": command_type,
        "value": value,
        "timestamp": datetime.now().isoformat()
    }

    # ========= 1️⃣ 本机直发 =========
    if conn:
        try:
            await conn.send(json.dumps(payload))
            print(f"⬆️ Command sent locally to {device_id}")
            return command_id
        except Exception as e:
            print(f"⚠️ Local send failed: {e}")
            app.ctx.ws_connections.pop(device_id, None)

    # ========= 2️⃣ Redis 发布 =========
    try:
        r = RedisClient.get()
        await r.publish(
            "device_commands",
            json.dumps({
                "device_id": device_id,
                "payload": payload
            })
        )
        print(f"📡 Command published to Redis for {device_id}")
    except Exception as e:
        print(f"❌ Redis publish error: {e}")

    return command_id


# =========================
# Redis 订阅（跨节点通信）
# =========================
async def command_subscriber(app):
    r = RedisClient.get()
    pubsub = r.pubsub()

    await pubsub.subscribe("device_commands")
    print("📡 Redis subscriber started")

    async for msg in pubsub.listen():
        if msg["type"] != "message":
            continue

        try:
            data = json.loads(msg["data"])
            device_id = data["device_id"]
            payload = data["payload"]

            conn = app.ctx.ws_connections.get(device_id)

            if conn:
                await conn.send(json.dumps(payload))
                print(f"📥 Redis command delivered to {device_id}")

        except Exception as e:
            print(f"❌ Subscriber error: {e}")


# =========================
# WebSocket Handler
# =========================
async def websocket_handler(request, ws):
    app = request.app
    device_id = None
    es = await DeviceService.get_event_storage()

    try:
        # =========================
        # 1️⃣ 鉴权
        # =========================
        auth_msg = await asyncio.wait_for(ws.recv(), timeout=30)
        data = json.loads(auth_msg)

        device_id = data.get("device_id")
        secret_key = data.get("secret_key")

        if data.get("type") != "AUTH":
            await ws.send(json.dumps({"error": "Invalid auth"}))
            return

        if not await DeviceService.authenticate_device(device_id, secret_key):
            await ws.send(json.dumps({"error": "Authentication failed"}))
            return

        await ws.send(json.dumps({"type": "AUTH_SUCCESS"}))

        # 注册连接
        app.ctx.ws_connections[device_id] = ws
        app.ctx.ws_clients.add(ws)

        print(f"✅ {device_id} connected")

        if es:
            await es.log(device_id, "WS_CONNECT", "Connected")

        # =========================
        # 2️⃣ 消息循环
        # =========================
        while True:
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=60)
                payload = json.loads(message)
                msg_type = payload.get("type")

                # PING
                if msg_type == "PING":
                    await ws.send(json.dumps({
                        "type": "PONG",
                        "timestamp": datetime.now().isoformat()
                    }))
                    await DeviceService.heartbeat(device_id, payload)

                # HEARTBEAT
                elif msg_type == "HEARTBEAT":
                    await DeviceService.heartbeat(device_id, payload)

                # 状态更新
                elif msg_type == "STATUS_REPORT":
                    await DeviceService.change_status(
                        device_id,
                        payload.get("status"),
                        payload.get("reason", "")
                    )

                # 命令响应
                elif msg_type == "COMMAND_RESP":
                    if es:
                        await es.log(
                            device_id,
                            "COMMAND_RESP",
                            f"id={payload.get('command_id')}, status={payload.get('status')}"
                        )

                else:
                    if es:
                        await es.log(device_id, "UNKNOWN_MSG", message)

            except asyncio.TimeoutError:
                # 心跳检测（服务端主动 ping）
                try:
                    await ws.send(json.dumps({"type": "PING"}))
                except Exception:
                    break

            except json.JSONDecodeError:
                print(f"⚠️ Invalid JSON from {device_id}")

            except Exception as e:
                print(f"⚠️ WS message error: {e}")
                break

    except Exception as e:
        print(f"⚠️ WS error: {e}")

    finally:
        # =========================
        # 3️⃣ 清理连接
        # =========================
        if device_id:
            app.ctx.ws_connections.pop(device_id, None)
            app.ctx.ws_clients.discard(ws)

            await DeviceService.change_status(
                device_id,
                "OFFLINE",
                "WebSocket disconnected"
            )

            if es:
                await es.log(device_id, "WS_DISCONNECT", "Disconnected")

            print(f"🛑 {device_id} disconnected")


# =========================
# 注册 WebSocket + 启动订阅
# =========================
def configure_websocket(app: Sanic):
    # 初始化连接池
    app.ctx.ws_connections = {}
    app.ctx.ws_clients = set()

    app.add_websocket_route(websocket_handler, "/ws/connect")

    # 启动 Redis 订阅任务
    @app.listener("after_server_start")
    async def start_ws_subscriber(app, _):
        task = asyncio.create_task(command_subscriber(app))
        app.ctx.tasks.append(task)