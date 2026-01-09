import json
from sanic import Sanic
from services.device_service import DeviceService, event_storage
from datetime import datetime
import uuid

# 活跃的 WebSocket 连接存储：{device_id: websocket_connection}
ACTIVE_CONNECTIONS = {}

def publish_command(device_id, command_type, value):
    conn = ACTIVE_CONNECTIONS.get(device_id)
    if not conn:
        print(f"❌ Command failed: Device {device_id} not connected via WebSocket.")
        event_storage.log(device_id, "COMMAND_FAIL", "Device WebSocket not connected.")
        return None 
        
    command_id = str(uuid.uuid4())[:8]
    payload = {
        "type": "COMMAND", # ⚠️ 原始代码中没有 type，现在改为 COMMAND
        "command_id": command_id,
        "command_type": command_type, 
        "value": value, 
        "timestamp": datetime.now().isoformat()
    }
    
    try:
        async def send_data():
            try:
                await conn.send(json.dumps(payload)) 
                print(f"⬆️ Command published to devices/{device_id}/command: {payload}")
            except Exception as e:
                print(f"⚠️ Failed to send command to {device_id}: {e}")
                # 连接失败，从活跃连接中移除
                del ACTIVE_CONNECTIONS[device_id]
                event_storage.log(device_id, "WS_DISCONNECT", "Connection lost during command send.")

        import asyncio
        asyncio.create_task(send_data()) # 在后台非阻塞发送
        return command_id
        
    except Exception:
        return None


async def websocket_handler(request, ws):
    """
    WebSocket 连接入口和消息循环处理。
    """
    device_id = None 
    
    try:
        # 1. 接收身份/鉴权消息
        auth_msg = await ws.recv()
        data = json.loads(auth_msg)
        device_id = data.get("device_id")
        secret_key = data.get("secret_key")
        
        # ⚠️ 确保鉴权消息中包含 AUTH 类型（方便区分）
        if data.get("type") != "AUTH" or not device_id or not secret_key:
            await ws.send(json.dumps({"error": "Missing or incorrect credentials/type"}))
            print("⚠️ WebSocket connection closed: Missing or incorrect credentials/type.")
            return

        # 2. 身份验证：使用现有 DeviceService 鉴权逻辑
        if not DeviceService.authenticate_device(device_id, secret_key):
            await ws.send(json.dumps({"error": "Authentication failed"}))
            print(f"❌ WebSocket connection closed: Auth failed for {device_id}.")
            return 
        
        # 3. 鉴权成功，注册连接
        # 修改响应类型为 AUTH_SUCCESS
        await ws.send(json.dumps({"type": "AUTH_SUCCESS", "msg": "Authentication successful"})) 

        ACTIVE_CONNECTIONS[device_id] = ws
        print(f"✅ Device {device_id} connected via WebSocket.")
        event_storage.log(device_id, "WS_CONNECT", "WebSocket authenticated and connected.")

        print(f"--- {device_id} handler: Entering message loop ---")

        async for message in ws:
            try:
                payload = json.loads(message)
                msg_type = payload.get("type") 

                if not any(d["device_id"] == device_id for d in DeviceService.list_devices()):
                    event_storage.log(device_id, "UNREGISTERED_MSG", f"Payload={message}")
                    print(f"⚠️ Ignored message from unregistered device: {device_id}")
                    continue

                if msg_type == "PING":
                    # 收到 PING，立即回复 PONG 
                    await ws.send(json.dumps({"type": "PONG", "timestamp": datetime.now().isoformat()})) 
                    # ⚠️ 记录心跳：PING/PONG 机制下，PING 替代了 HEARTBEAT
                    DeviceService.heartbeat(device_id, payload) 
                    print(f"💙 Received PING from {device_id}. Sent PONG.")

                elif msg_type == "HEARTBEAT": # 兼容旧的 HEARTBEAT 类型
                    DeviceService.heartbeat(device_id, payload) 
                    print(f"💙 Received HEARTBEAT (Legacy) from {device_id}. Status: {payload.get('status')}")

                elif msg_type == "STATUS_REPORT":
                    DeviceService.change_status(
                        device_id,
                        payload.get("status"),
                        payload.get("reason", "")
                    )
                    print(f"🔄 Received STATUS_REPORT from {device_id}: {payload.get('status')}")

                elif msg_type == "COMMAND_RESP":
                    command_id = payload.get("command_id")
                    status = payload.get("status")
                    message = payload.get("message")
                    
                    event_storage.log(
                        device_id,
                        "COMMAND_RESP",
                        f"ID={command_id}, Status={status}, Message={message}"
                    )
                    print(f"✔️ Command {command_id} response received from {device_id}.")

                else:
                    event_storage.log(device_id, "UNKNOWN_MSG", f"Payload={message}")
                    
            except json.JSONDecodeError:
                print(f"⚠️ Invalid JSON from {device_id}: {message}")
            except Exception as e:
                print(f"⚠️ Error processing WS message from {device_id}: {e}")

    except Exception as e:
        print(f"⚠️ WebSocket connection closed/error for {device_id}: {e}")

    finally:
        print(f"--- {device_id} handler: Exiting finally block ---")
        # 5. 清理连接
        if device_id and device_id in ACTIVE_CONNECTIONS:
            # ⚠️ 主动将设备状态置为 OFFLINE，避免等待 offline_checker
            DeviceService.change_status(device_id, "OFFLINE", "WS disconnected unexpectedly.")
            
            del ACTIVE_CONNECTIONS[device_id]
            print(f"🛑 Device {device_id} disconnected from WebSocket.")
            event_storage.log(device_id, "WS_DISCONNECT", "WebSocket connection closed.")


def configure_websocket(app: Sanic):
    """在 Sanic 应用中注册 WebSocket 路由。"""
    # 注册 WebSocket 路由
    app.add_websocket_route(websocket_handler, "/ws/connect")
    print("✅ WebSocket route /ws/connect registered.")