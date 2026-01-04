from sanic import Sanic
from sanic.response import json
import threading
from services.offline_checker import offline_checker
from routes.device_routes import device_bp, group_bp, auth_bp
from services.mqtt_service import start_mqtt_service

app = Sanic("DeviceManager")

# 注册蓝图
app.blueprint(device_bp)
app.blueprint(group_bp)
app.blueprint(auth_bp)

# 启动离线检测线程
threading.Thread(target=offline_checker, daemon=True).start()
print("🕒 Offline checker started in thread.") 

# 启动 MQTT 服务（非阻塞）
start_mqtt_service()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=True)