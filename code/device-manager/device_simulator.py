import asyncio
import json
import time
import random
import websockets

# --- 配置信息 ---
URI = "ws://localhost:8000/ws/connect" 
DEVICE_ID = "bike001"
SECRET_KEY = "my_secure_key" 

# --- 全局状态 ---
STOP_FLAG = asyncio.Event()

# 1. 命令处理函数 (Device -> Cloud)
async def send_command_response(websocket, command_id, status_code, message):
    """设备发送命令执行结果给云端"""
    payload = {
        "type": "COMMAND_RESP",
        "command_id": command_id,
        "status": status_code,
        "message": message,
        "timestamp": time.time()
    }
    await websocket.send(json.dumps(payload))
    print(f"⬆️ Command Response sent: {status_code}")

# 2. 消息接收循环 (Cloud -> Device)
async def receive_messages(websocket):
    """持续接收云端下发的消息，主要是命令"""
    try:
        async for message in websocket: 
            command = json.loads(message)
            command_id = command.get("command_id")
            cmd_type = command.get("command_type")
            cmd_value = command.get("value")
            
            print(f"⬇️ Received Command {command_id}: {cmd_type}={cmd_value}")
            
            status_code = 200
            result_msg = "Command executed successfully."

            if cmd_type == "LOCK":
                print(f"--- DEVICE ACTION: Locking device ---")
            # ... 其他命令处理逻辑 ...

            # 模拟响应
            await send_command_response(websocket, command_id, status_code, result_msg)
            
    except websockets.ConnectionClosedOK:
        print("❌ WebSocket connection closed gracefully by server.")
    except Exception as e:
        print(f"⚠️ Error in receive loop: {e}")
    finally:
        STOP_FLAG.set() # 出现连接问题时，通知主循环停止

# 3. 发送函数
async def send_heartbeat(websocket):
    """发送设备心跳"""
    payload = json.dumps({
        "type": "HEARTBEAT",
        "status": "ONLINE"
    })
    await websocket.send(payload)
    print(f"[Heartbeat] {payload}")

async def send_status_change(websocket, status, reason=""):
    """发送设备状态变更"""
    payload = json.dumps({
        "type": "STATUS_REPORT",
        "status": status, 
        "reason": reason
    })
    await websocket.send(payload)
    print(f"[Status] {payload}")


# 4. 主连接和循环
async def simulator_main():
    try:
        # 使用 websockets.connect 建立连接
        async with websockets.connect(URI) as websocket:
            print(f"✅ WebSocket connected. Attempting authentication...")

            # --- 1. 发送鉴权信息  ---
            auth_payload = json.dumps({
                "device_id": DEVICE_ID,
                "secret_key": SECRET_KEY
            })
            await websocket.send(auth_payload)
            
            # 2. 接收鉴权结果
            auth_response_str = await asyncio.wait_for(websocket.recv(), timeout=5)
            auth_response = json.loads(auth_response_str)
            
            if "error" in auth_response:
                print(f"❌ Authentication failed: {auth_response['error']}")
                return 
            
            print("✅ Authentication successful. Starting heartbeat loop.")

            # 3. 启动接收消息的 Task，使其在后台持续运行
            receive_task = asyncio.create_task(receive_messages(websocket))

            # 4. 主循环：发送心跳 
            try:
                while not STOP_FLAG.is_set():
                    await send_heartbeat(websocket)

                    if random.random() < 0.1:
                        await send_status_change(websocket, "FAULT", "motor_error")

                    await asyncio.sleep(10)
                
            except asyncio.CancelledError:
                print("\n🚨 Heartbeat loop cancelled. Preparing to exit.")

            finally:
                receive_task.cancel() 
            
    except websockets.exceptions.ConnectionClosed as e:
        print(f"❌ Connection closed: {e.code} {e.reason}")
    except asyncio.TimeoutError:
        print("❌ Server did not respond to authentication in time.")
    except Exception as e:
        print(f"Connection error: {e}")

if __name__ == "__main__":
    print(f"🚀 Device Simulator started for {DEVICE_ID}.")
    asyncio.run(simulator_main())