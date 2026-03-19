import json
from sanic import Sanic
from services.device_service import DeviceService
from datetime import datetime
import uuid
import asyncio

# 活跃连接
ACTIVE_CONNECTIONS = {}


# =========================
# 发送命令
# =========================
def publish_command(device_id, command_type, value):
    conn = ACTIVE_CONNECTIONS.get(device_id)
    es = DeviceService.get_event_storage()

    if not conn:
        print(f"❌ Command failed: {device_id} not connected.")
        if es:
            es.log(device_id, "COMMAND_FAIL", "WebSocket not connected.")
        return None

    command_id = str(uuid.uuid4())[:8]

    payload = {
        "type": "COMMAND",
        "command_id": command_id,
        "command_type": command_type,
        "value": value,
        "timestamp": datetime.now().isoformat()
    }

    async def send_data():
        try:
            await conn.send(json.dumps(payload))
            print(f"⬆️ Command sent to {device_id}: {payload}")
        except Exception as e:
            print(f"⚠️ Send failed to {device_id}: {e}")
            ACTIVE_CONNECTIONS.pop(device_id, None)

            if es:
                es.log(device_id, "WS_DISCONNECT", "Send failed, connection removed.")

    asyncio.create_task(send_data())
    return command_id


# =========================
# WebSocket Handler
# =========================
async def websocket_handler(request, ws):
    device_id = None
    es = DeviceService.get_event_storage()

    try:
        # 1️⃣ 鉴权
        auth_msg = await ws.recv()
        data = json.loads(auth_msg)

        device_id = data.get("device_id")
        secret_key = data.get("secret_key")

        if data.get("type") != "AUTH" or not device_id or not secret_key:
            await ws.send(json.dumps({"error": "Invalid auth"}))
            return

        if not DeviceService.authenticate_device(device_id, secret_key):
            await ws.send(json.dumps({"error": "Authentication failed"}))
            return

        # 2️⃣ 注册连接
        await ws.send(json.dumps({"type": "AUTH_SUCCESS"}))

        ACTIVE_CONNECTIONS[device_id] = ws
        print(f"✅ {device_id} connected")

        if es:
            es.log(device_id, "WS_CONNECT", "Connected")

        # 3️⃣ 消息循环
        async for message in ws:
            try:
                payload = json.loads(message)
                msg_type = payload.get("type")

                # 防御：设备不存在
                devices = DeviceService.list_devices()
                if not any(d["device_id"] == device_id for d in devices):
                    if es:
                        es.log(device_id, "UNREGISTERED_MSG", message)
                    continue

                # =========================
                # PING → PONG
                # =========================
                if msg_type == "PING":
                    await ws.send(json.dumps({
                        "type": "PONG",
                        "timestamp": datetime.now().isoformat()
                    }))

                    DeviceService.heartbeat(device_id, payload)
                    print(f"💙 PING from {device_id}")

                # =========================
                # 兼容 HEARTBEAT
                # =========================
                elif msg_type == "HEARTBEAT":
                    DeviceService.heartbeat(device_id, payload)

                # =========================
                # 状态上报
                # =========================
                elif msg_type == "STATUS_REPORT":
                    DeviceService.change_status(
                        device_id,
                        payload.get("status"),
                        payload.get("reason", "")
                    )

                # =========================
                # 命令响应
                # =========================
                elif msg_type == "COMMAND_RESP":
                    if es:
                        es.log(
                            device_id,
                            "COMMAND_RESP",
                            f"id={payload.get('command_id')}, status={payload.get('status')}"
                        )

                else:
                    if es:
                        es.log(device_id, "UNKNOWN_MSG", message)

            except json.JSONDecodeError:
                print(f"⚠️ Invalid JSON from {device_id}")
            except Exception as e:
                print(f"⚠️ WS message error: {e}")

    except Exception as e:
        print(f"⚠️ WS error: {e}")

    finally:
        # 4️⃣ 清理连接
        if device_id:
            ACTIVE_CONNECTIONS.pop(device_id, None)

            DeviceService.change_status(
                device_id,
                "OFFLINE",
                "WebSocket disconnected"
            )

            if es:
                es.log(device_id, "WS_DISCONNECT", "Disconnected")

            print(f"🛑 {device_id} disconnected")


# =========================
# 注册路由
# =========================
def configure_websocket(app: Sanic):
    app.add_websocket_route(websocket_handler, "/ws/connect")
    print("✅ WebSocket /ws/connect ready")