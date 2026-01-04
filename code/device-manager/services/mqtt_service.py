import json
import paho.mqtt.client as mqtt
from services.device_service import DeviceService, event_storage # 导入 event_storage
from datetime import datetime
import uuid

BROKER = "localhost"
PORT = 1883

# 全局客户端实例
client = mqtt.Client() 

def on_connect(client, userdata, flags, rc):
    print("✅ MQTT Connected, rc =", rc)
    # 订阅心跳、状态和命令响应主题
    client.subscribe("devices/+/heartbeat")
    client.subscribe("devices/+/status")
    client.subscribe("devices/+/command_resp")

def on_message(client, userdata, msg):
    try:
        topic = msg.topic
        payload = json.loads(msg.payload.decode())
        print(f"[MQTT] {topic} -> {payload}")

        device_id = topic.split("/")[1]

        # --- 消息分流 ---
        if topic.endswith("/heartbeat"):
            # 假设心跳数据不需要鉴权，因为连接鉴权已经完成
            DeviceService.heartbeat(device_id, payload)

        elif topic.endswith("/status"):
            DeviceService.change_status(
                device_id,
                payload.get("status"),
                payload.get("reason", "")
            )
        
        elif topic.endswith("/command_resp"):
            # 接收到设备对云端指令的执行结果反馈
            command_id = payload.get("command_id")
            status = payload.get("status")
            message = payload.get("message")
            
            # 记录指令反馈事件
            event_storage.log(
                device_id,
                "COMMAND_RESP",
                f"ID={command_id}, Status={status}, Message={message}"
            )
            print(f"✔️ Command {command_id} response received.")
            
    except Exception as e:
        print(f"⚠️ Error processing MQTT message: {e}")

def publish_command(device_id, command_type, value):
    """供 Sanic 服务调用的命令发布方法"""
    topic = f"devices/{device_id}/command"
    payload = {
        "command_id": str(uuid.uuid4())[:8], # 唯一命令ID
        "command_type": command_type, 
        "value": value, 
        "timestamp": datetime.now().isoformat()
    }
    client.publish(topic, json.dumps(payload))
    print(f"⬆️ Command published to {topic}: {payload}")
    return payload["command_id"] # 返回 command_id 供记录

# --- 新增的启动函数，取代了底部的阻塞代码 ---
def start_mqtt_service():
    """初始化并启动 MQTT 客户端在后台线程中运行。"""
    
    client.on_connect = on_connect
    client.on_message = on_message
    
    try:
        client.connect(BROKER, PORT, 60)
        client.loop_start() # 关键：使用 loop_start() 启动后台线程
        print("✅ MQTT Service started (background loop).")
    except Exception as e:
        print(f"❌ MQTT Connection failed: {e}")

