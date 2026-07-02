import asyncio
import json
import time
import random
import websockets

# =========================
# 配置
# =========================
URI = "ws://localhost:8001/ws/connect"
DEVICE_ID = "bike001"
SECRET_KEY = "my_secure_key"

PING_INTERVAL = 10
PONG_TIMEOUT = 5
MAX_PONG_MISSED = 3

RECONNECT_DELAY = 5


# =========================
# 全局状态
# =========================
STOP_FLAG = asyncio.Event()
PONG_RECEIVED = asyncio.Event()
MISSED_PONG = 0


# =========================
# 工具函数
# =========================
def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}")


# =========================
# 命令响应
# =========================
async def send_command_response(ws, command_id, status=200, msg="OK"):
    await asyncio.sleep(random.uniform(0.1, 1.0))

    payload = {
        "type": "COMMAND_RESP",
        "command_id": command_id,
        "status": status,
        "message": msg,
        "timestamp": time.time()
    }

    await ws.send(json.dumps(payload))
    log(f"⬆️ RESP -> {command_id} [{status}]")


# =========================
# 接收消息
# =========================
async def receive_loop(ws):
    global MISSED_PONG

    try:
        async for message in ws:
            payload = json.loads(message)
            t = payload.get("type")

            # =========================
            # 命令处理
            # =========================
            if t == "COMMAND":
                cid = payload.get("command_id")
                cmd = payload.get("command_type")
                val = payload.get("value")

                log(f"⬇️ CMD {cid}: {cmd}={val}")

                # 模拟执行
                if cmd == "LOCK":
                    log("🔒 Device locked")

                elif cmd == "UNLOCK":
                    log("🔓 Device unlocked")

                else:
                    log(f"❓ Unknown command: {cmd}")

                await send_command_response(ws, cid)

            # =========================
            # 心跳响应
            # =========================
            elif t == "PONG":
                PONG_RECEIVED.set()
                MISSED_PONG = 0
                log("💓 PONG received")

            elif t == "PING":
                await ws.send(json.dumps({
                    "type": "PONG",
                    "timestamp": time.time()
                }))

            elif t == "AUTH_SUCCESS":
                pass

            else:
                log(f"⚠️ Unknown msg: {payload}")

    except Exception as e:
        log(f"❌ Receive error: {e}")

    finally:
        STOP_FLAG.set()


# =========================
# 发送 PING
# =========================
async def send_ping(ws):
    payload = {
        "type": "PING",
        "timestamp": time.time()
    }
    await ws.send(json.dumps(payload))
    log("⬆️ PING")


# =========================
# 状态上报（可选）
# =========================
async def send_status(ws):
    payload = {
        "type": "STATUS_REPORT",
        "status": random.choice(["ONLINE", "FAULT"]),
        "reason": "simulated"
    }
    await ws.send(json.dumps(payload))
    log("📊 STATUS_REPORT")


# =========================
# 主逻辑
# =========================
async def run_device():
    global MISSED_PONG

    while True:
        try:
            log("🔌 Connecting...")

            async with websockets.connect(URI) as ws:
                STOP_FLAG.clear()

                # =========================
                # AUTH
                # =========================
                await ws.send(json.dumps({
                    "type": "AUTH",
                    "device_id": DEVICE_ID,
                    "secret_key": SECRET_KEY
                }))

                resp = await asyncio.wait_for(ws.recv(), timeout=5)
                resp = json.loads(resp)

                if "error" in resp:
                    log(f"❌ AUTH FAILED: {resp}")
                    return

                log("✅ AUTH OK")

                MISSED_PONG = 0

                # 启动接收任务
                recv_task = asyncio.create_task(receive_loop(ws))

                # =========================
                # 主循环
                # =========================
                while not STOP_FLAG.is_set():

                    PONG_RECEIVED.clear()

                    await send_ping(ws)

                    try:
                        await asyncio.wait_for(
                            PONG_RECEIVED.wait(),
                            timeout=PONG_TIMEOUT
                        )
                    except asyncio.TimeoutError:
                        MISSED_PONG += 1
                        log(f"❌ Missed PONG {MISSED_PONG}")

                        if MISSED_PONG >= MAX_PONG_MISSED:
                            log("🛑 Too many missed PONG, reconnecting...")
                            break

                    # 随机状态上报
                    if random.random() < 0.1:
                        await send_status(ws)

                    # 🔥 模拟随机掉线（测试你的系统）
                    if random.random() < 0.02:
                        log("💥 Simulated crash!")
                        break

                    await asyncio.sleep(PING_INTERVAL)

                recv_task.cancel()

        except Exception as e:
            log(f"❌ Connection error: {e}")

        log(f"🔁 Reconnecting in {RECONNECT_DELAY}s...\n")
        await asyncio.sleep(RECONNECT_DELAY)


# =========================
# 启动
# =========================
if __name__ == "__main__":
    log(f"🚀 Simulator start: {DEVICE_ID}")
    try:
        asyncio.run(run_device())
    except KeyboardInterrupt:
        print("\n👋 模拟器已停止")