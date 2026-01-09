import asyncio
import json
import time
import random
import websockets

# --- 配置信息 ---
URI = "ws://localhost:8000/ws/connect" 
DEVICE_ID = "bike001"
SECRET_KEY = "my_secure_key" 

# --- 心跳配置 (新增/修改) ---
PING_INTERVAL = 10      # 秒：设备发送 PING 的周期
PONG_TIMEOUT = 5        # 秒：等待 PONG 响应的超时时间
MAX_PONG_MISSED = 3     # 允许连续丢失的 PONG 次数
# HEARTBEAT_TIMEOUT = 30 # (云端使用，设备端不需要)

# --- 全局状态 ---
STOP_FLAG = asyncio.Event()
PONG_RECEIVED = asyncio.Event() # 用于等待 PONG 响应
MISSED_PONG_COUNT = 0           # 连续丢失 PONG 的计数器

# 1. 命令处理函数 (Device -> Cloud)
async def send_command_response(websocket, command_id, status_code, message):
    """设备发送命令执行结果给云端"""
    # 模拟命令执行和网络传输延迟
    await asyncio.sleep(random.uniform(0.1, 1.5)) 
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
    """持续接收云端下发的消息，主要是命令和 PONG 响应"""
    global MISSED_PONG_COUNT
    try:
        async for message in websocket: 
            payload = json.loads(message)
            msg_type = payload.get("type")

            if msg_type == "COMMAND":
                command_id = payload.get("command_id")
                cmd_type = payload.get("command_type")
                cmd_value = payload.get("value")
                
                print(f"⬇️ Received Command {command_id}: {cmd_type}={cmd_value}")
                
                status_code = 200
                result_msg = "Command executed successfully."

                if cmd_type == "LOCK":
                    print(f"--- DEVICE ACTION: Locking device ---")
                # ... 其他命令处理逻辑 ...

                # 模拟响应
                await send_command_response(websocket, command_id, status_code, result_msg)
            
            elif msg_type == "PONG":
                PONG_RECEIVED.set() # 收到 PONG，设置事件
                MISSED_PONG_COUNT = 0
                print(f"⬇️ Received PONG. Connection confirmed.")
                
            elif msg_type == "AUTH_SUCCESS":
                # 忽略，由主循环处理
                pass

            else:
                print(f"⬇️ Received Unknown message: {message}")
                
    except websockets.ConnectionClosedOK:
        print("❌ WebSocket connection closed gracefully by server.")
    except Exception as e:
        print(f"⚠️ Error in receive loop: {e}")
    finally:
        STOP_FLAG.set() # 出现连接问题时，通知主循环停止

# 3. 发送函数
async def send_ping(websocket):
    """发送设备 PING 消息 (替代 HEARTBEAT)"""
    payload = json.dumps({
        "type": "PING",
        "timestamp": time.time()
    })
    await websocket.send(payload)
    print(f"⬆️ PING sent.")

async def send_status_report(websocket, status, reason=""):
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
    global MISSED_PONG_COUNT
    while not STOP_FLAG.is_set():
        try:
            # 使用 websockets.connect 建立连接
            async with websockets.connect(URI) as websocket:
                print(f"✅ WebSocket connected. Attempting authentication...")

                # --- 1. 发送鉴权信息  ---
                auth_payload = json.dumps({
                    "device_id": DEVICE_ID,
                    "secret_key": SECRET_KEY,
                    "type": "AUTH" # 新增类型，便于服务器区分
                })
                await websocket.send(auth_payload)
                
                # 2. 接收鉴权结果
                auth_response_str = await asyncio.wait_for(websocket.recv(), timeout=5)
                auth_response = json.loads(auth_response_str)
                
                if "error" in auth_response:
                    print(f"❌ Authentication failed: {auth_response['error']}")
                    return 
                
                print("✅ Authentication successful. Starting PING loop.")
                MISSED_PONG_COUNT = 0 # 重置计数器

                # 3. 启动接收消息的 Task，使其在后台持续运行
                receive_task = asyncio.create_task(receive_messages(websocket))

                # 4. 主循环：发送 PING 并检查 PONG
                try:
                    while not STOP_FLAG.is_set():
                        
                        # 清除上次的 PONG 标记
                        PONG_RECEIVED.clear() 
                        
                        await send_ping(websocket)

                        # 等待 PONG 响应
                        try:
                            await asyncio.wait_for(PONG_RECEIVED.wait(), timeout=PONG_TIMEOUT)
                            # PONG 收到，MISSED_PONG_COUNT 已在 receive_messages 中重置

                        except asyncio.TimeoutError:
                            MISSED_PONG_COUNT += 1
                            print(f"❌ PING timeout. Missed PONG count: {MISSED_PONG_COUNT}/{MAX_PONG_MISSED}")
                            
                            if MISSED_PONG_COUNT >= MAX_PONG_MISSED:
                                print(f"🛑 Max missed PONGs reached. Closing connection for re-establishment.")
                                raise websockets.exceptions.ConnectionClosed(1006, "Heartbeat timeout")
                        
                        # 模拟状态变更上报
                        if random.random() < 0.05:
                            await send_status_report(websocket, "FAULT", "network_glitch")

                        # PING_INTERVAL 是发送 PING 的周期
                        await asyncio.sleep(PING_INTERVAL)

                except asyncio.CancelledError:
                    print("\n🚨 PING loop cancelled. Preparing to exit.")

                finally:
                    receive_task.cancel() 
                
        except websockets.exceptions.ConnectionClosed as e:
            print(f"❌ Connection closed: {e.code} {e.reason}. Retrying in 5 seconds...")
            # 标记 STOP_FLAG 为 False 以继续外层 while True
            STOP_FLAG.clear() 
            await asyncio.sleep(5)
            
        except asyncio.TimeoutError:
            print("❌ Server did not respond to authentication/PONG in time. Retrying in 5 seconds...")
            await asyncio.sleep(5)
            
        except Exception as e:
            print(f"Connection error: {e}. Retrying in 10 seconds...")
            await asyncio.sleep(10)

if __name__ == "__main__":
    print(f"🚀 Device Simulator started for {DEVICE_ID}.")
    asyncio.run(simulator_main())