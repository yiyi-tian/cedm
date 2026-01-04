import time
import json
import random
import paho.mqtt.client as mqtt

# --- 配置信息 ---
BROKER = "localhost"
PORT = 1883
DEVICE_ID = "bike001"
SECRET_KEY = "my_secure_key" 

# --- 初始化 MQTT 客户端 ---
client = mqtt.Client()
client._client_id = DEVICE_ID.encode()

# 设置鉴权信息：用于连接时由 Broker 验证
client.username_pw_set(username=DEVICE_ID, password=SECRET_KEY) 

# --- 消息处理函数：分流 ---

# 1. 命令处理函数 (Device -> Cloud)
def send_command_response(command_id, status_code, message):
    """设备发送命令执行结果给云端"""
    topic = f"devices/{DEVICE_ID}/command_resp"
    payload = {
        "command_id": command_id,
        "status": status_code,
        "message": message,
        "timestamp": time.time()
    }
    client.publish(topic, json.dumps(payload))
    print(f"⬆️ Command Response sent: {status_code}")

# 2. 命令接收函数 (Cloud -> Device)
def on_command_message(client, userdata, msg):
    """处理云端下发的远程控制/配置命令"""
    try:
        command = json.loads(msg.payload.decode())
        command_id = command.get("command_id")
        cmd_type = command.get("command_type")
        cmd_value = command.get("value")
        
        print(f"⬇️ Received Command {command_id}: {cmd_type}={cmd_value}")
        
        status_code = 200
        result_msg = "Command executed successfully."

        if cmd_type == "LOCK":
            print(f"--- DEVICE ACTION: Locking device ---")
        elif cmd_type == "SET_SPEED_LIMIT":
            print(f"--- DEVICE ACTION: Setting speed limit to {cmd_value} km/h ---")
        else:
            status_code = 400
            result_msg = f"Unknown command type: {cmd_type}"

        # 模拟响应
        send_command_response(command_id, status_code, result_msg)
        
    except Exception as e:
        print(f"⚠️ Error processing command: {e}")

# 3. Paho-MQTT 默认消息回调（用于主题分流）
def on_message(client, userdata, msg):
    """根据主题将消息分发到不同的处理函数"""
    if msg.topic.endswith("/command"):
        # 如果是命令主题，交给命令处理函数
        on_command_message(client, userdata, msg)
        return

# --- 连接和主循环 ---

def on_connect(client, userdata, flags, rc):
    """连接成功后订阅主题"""
    if rc == 0:
        print("✅ MQTT Connected.")
        # 设备需要订阅命令主题来接收云端指令
        client.subscribe(f"devices/{DEVICE_ID}/command")
        print(f"Subscribed to devices/{DEVICE_ID}/command")
    else:
        # 如果 Broker 拒绝连接（例如鉴权失败），rc 不为 0
        print(f"❌ MQTT Connection failed with result code {rc}")

client.on_connect = on_connect
client.on_message = on_message # 绑定分流函数

try:
    client.connect(BROKER, PORT, 60)
except Exception as e:
    print(f"Connection error: {e}")
    exit()

# 使用 loop_start() 在后台线程运行 MQTT 循环，这样主线程可以继续执行心跳发送
client.loop_start() 
print("🚀 Device Simulator started. MQTT loop running in background.")


# --- 主应用逻辑：发送心跳 ---

def send_heartbeat():
    """发送设备心跳和状态"""
    payload = json.dumps({"status": "ONLINE"})
    topic = f"devices/{DEVICE_ID}/heartbeat"
    client.publish(topic, payload)
    print(f"[Heartbeat] {payload}")

def send_status_change(status, reason=""):
    """发送设备状态变更"""
    payload = json.dumps({"status": status, "reason": reason})
    topic = f"devices/{DEVICE_ID}/status"
    client.publish(topic, payload)
    print(f"[Status] {payload}")


# 主循环
while True:
    # 检查 MQTT 客户端是否仍在运行（如果 Broker 断开，它可能会停止）
    if not client.is_connected():
        print("❌ MQTT connection lost, attempting to reconnect...")
        client.reconnect()
        time.sleep(5)
        continue

    send_heartbeat()

    if random.random() < 0.1:
        send_status_change("FAULT", "motor_error")

    time.sleep(10)