"""
设备管理服务 - FastAPI HTTP接口
提供RESTful API供外部系统调用
"""

from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
import asyncio
import json
import logging
from typing import Dict, Any, Optional
from datetime import datetime
import redis
import paho.mqtt.client as mqtt
from pydantic import BaseModel

from device_service import SelfDrivingEngine, DeviceAPI


# Pydantic模型用于请求验证
class DeviceRegisterRequest(BaseModel):
    """设备注册请求模型"""
    device_type: str
    ip_address: str
    port: int
    location: Optional[Dict[str, float]] = None
    capabilities: Optional[list] = None
    metadata: Optional[Dict[str, Any]] = None


class HeartbeatRequest(BaseModel):
    """心跳请求模型"""
    status: Optional[str] = None
    load_score: Optional[float] = None
    health_score: Optional[float] = None
    network_latency: Optional[float] = None
    metadata: Optional[Dict[str, Any]] = None


class TaskSubmitRequest(BaseModel):
    """任务提交请求模型"""
    task_type: str
    priority: Optional[int] = 1
    target_device_type: str
    requirements: Optional[Dict[str, Any]] = None


class APIServer:
    """API服务器类"""
    
    def __init__(self, host: str = "0.0.0.0", port: int = 8000):
        self.host = host
        self.port = port
        self.app = FastAPI(
            title="云边端设备管理服务",
            description="自驱类需求实现 - 智能调度与资源优化",
            version="1.0.0"
        )
        
        # 配置CORS
        self.app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        
        # 初始化组件
        self._init_components()
        self._setup_routes()
    
    def _init_components(self):
        """初始化组件"""
        # 初始化Redis
        self.redis_client = redis.Redis(
            host='localhost',
            port=6379,
            db=0,
            decode_responses=True
        )
        
        # 初始化MQTT
        self.mqtt_client = mqtt.Client()
        self.mqtt_client.connect("localhost", 1883, 60)
        self.mqtt_client.loop_start()
        
        # 初始化自驱引擎和API
        self.engine = SelfDrivingEngine(self.redis_client, self.mqtt_client)
        self.api = DeviceAPI(self.engine)
        
        logging.info("API服务器组件初始化完成")
    
    def _setup_routes(self):
        """设置路由"""
        
        @self.app.get("/")
        async def root():
            """根路径"""
            return {
                "message": "云边端设备管理服务 - 自驱类需求实现",
                "version": "1.0.0",
                "endpoints": {
                    "设备注册": "/api/v1/devices/register",
                    "设备心跳": "/api/v1/devices/{device_id}/heartbeat",
                    "设备列表": "/api/v1/devices",
                    "任务提交": "/api/v1/tasks/submit",
                    "系统统计": "/api/v1/stats"
                }
            }
        
        @self.app.post("/api/v1/devices/register")
        async def register_device(request: DeviceRegisterRequest):
            """设备注册接口"""
            try:
                result = await self.api.handle_register(request.dict())
                if result["success"]:
                    return result
                else:
                    raise HTTPException(status_code=400, detail=result["message"])
            except Exception as e:
                logging.error(f"设备注册失败: {str(e)}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.app.post("/api/v1/devices/{device_id}/heartbeat")
        async def device_heartbeat(device_id: str, request: HeartbeatRequest):
            """设备心跳接口"""
            try:
                result = await self.api.handle_heartbeat(device_id, request.dict())
                if result["success"]:
                    return result
                else:
                    raise HTTPException(status_code=400, detail=result["message"])
            except Exception as e:
                logging.error(f"心跳处理失败: {str(e)}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.app.get("/api/v1/devices")
        async def get_devices(status: Optional[str] = None):
            """获取设备列表"""
            try:
                result = await self.api.get_devices(status)
                return result
            except Exception as e:
                logging.error(f"获取设备列表失败: {str(e)}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.app.get("/api/v1/devices/{device_id}")
        async def get_device(device_id: str):
            """获取单个设备详情"""
            try:
                result = await self.api.get_device(device_id)
                if result["success"]:
                    return result
                else:
                    raise HTTPException(status_code=404, detail=result["message"])
            except Exception as e:
                logging.error(f"获取设备详情失败: {str(e)}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.app.post("/api/v1/tasks/submit")
        async def submit_task(request: TaskSubmitRequest):
            """提交任务"""
            try:
                result = await self.api.handle_submit_task(request.dict())
                if result["success"]:
                    return result
                else:
                    raise HTTPException(status_code=400, detail=result["message"])
            except Exception as e:
                logging.error(f"任务提交失败: {str(e)}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.app.get("/api/v1/stats")
        async def get_stats():
            """获取系统统计信息"""
            try:
                result = await self.api.get_stats()
                return result
            except Exception as e:
                logging.error(f"获取统计信息失败: {str(e)}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.app.get("/api/v1/health")
        async def health_check():
            """健康检查"""
            return {
                "status": "healthy",
                "timestamp": datetime.now().isoformat(),
                "services": {
                    "redis": self.redis_client.ping(),
                    "mqtt": self.mqtt_client.is_connected()
                }
            }
        
        @self.app.post("/api/v1/devices/{device_id}/command")
        async def send_command(device_id: str, command: Dict[str, Any]):
            """发送控制命令到设备"""
            try:
                # 通过MQTT发布命令
                topic = f"device/{device_id}/command"
                payload = json.dumps({
                    "command": command,
                    "timestamp": datetime.now().isoformat()
                })
                
                self.mqtt_client.publish(topic, payload)
                
                return {
                    "success": True,
                    "message": f"命令已发送到设备 {device_id}",
                    "topic": topic
                }
            except Exception as e:
                logging.error(f"发送命令失败: {str(e)}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.app.get("/api/v1/dashboard")
        async def get_dashboard():
            """获取仪表板数据"""
            try:
                stats = await self.api.get_stats()
                devices = await self.api.get_devices()
                
                # 最近24小时设备状态变化
                recent_devices = []
                for device in devices.get("devices", [])[:10]:
                    recent_devices.append({
                        "id": device["device_id"],
                        "type": device["device_type"],
                        "status": device["status"],
                        "last_heartbeat": device["last_heartbeat"],
                        "load_score": device["load_score"],
                        "health_score": device["health_score"]
                    })
                
                return {
                    "success": True,
                    "dashboard": {
                        "overview": stats.get("stats", {}),
                        "recent_devices": recent_devices,
                        "alerts": await self._get_active_alerts()
                    }
                }
            except Exception as e:
                logging.error(f"获取仪表板数据失败: {str(e)}")
                raise HTTPException(status_code=500, detail=str(e))
    
    async def _get_active_alerts(self) -> list:
        """获取活动告警"""
        alerts = []
        
        # 检查离线设备
        for device in self.engine.devices.values():
            if device.status.value == "offline":
                alerts.append({
                    "type": "device_offline",
                    "device_id": device.device_id,
                    "message": f"设备 {device.device_id} 已离线",
                    "severity": "warning",
                    "timestamp": device.last_heartbeat.isoformat()
                })
            
            # 检查健康评分
            if device.health_score < 0.3:
                alerts.append({
                    "type": "device_unhealthy",
                    "device_id": device.device_id,
                    "message": f"设备 {device.device_id} 健康度过低",
                    "severity": "critical",
                    "timestamp": datetime.now().isoformat()
                })
        
        return alerts
    
    def run(self):
        """运行服务器"""
        uvicorn.run(self.app, host=self.host, port=self.port)


# MQTT消息处理器
class MQTTHandler:
    """MQTT消息处理器"""
    
    def __init__(self, engine: SelfDrivingEngine):
        self.engine = engine
        self.client = mqtt.Client()
        self._setup_callbacks()
    
    def _setup_callbacks(self):
        """设置MQTT回调"""
        
        def on_connect(client, userdata, flags, rc):
            if rc == 0:
                logging.info("MQTT连接成功")
                # 订阅主题
                client.subscribe("device/+/register")
                client.subscribe("device/+/heartbeat")
                client.subscribe("system/+/response")
            else:
                logging.error(f"MQTT连接失败，错误码: {rc}")
        
        def on_message(client, userdata, msg):
            try:
                topic = msg.topic
                payload = json.loads(msg.payload.decode())
                
                logging.info(f"收到MQTT消息: {topic}")
                
                # 处理设备注册
                if "register" in topic:
                    device_id = topic.split('/')[1]
                    asyncio.create_task(self._handle_device_register(device_id, payload))
                
                # 处理设备心跳
                elif "heartbeat" in topic:
                    device_id = topic.split('/')[1]
                    asyncio.create_task(self._handle_device_heartbeat(device_id, payload))
                
            except Exception as e:
                logging.error(f"处理MQTT消息失败: {str(e)}")
        
        self.client.on_connect = on_connect
        self.client.on_message = on_message
    
    async def _handle_device_register(self, device_id: str, payload: Dict[str, Any]):
        """处理设备注册消息"""
        result = await self.engine.register_device(payload)
        
        # 发送响应
        response_topic = f"device/{device_id}/register_response"
        self.client.publish(response_topic, json.dumps(result))
    
    async def _handle_device_heartbeat(self, device_id: str, payload: Dict[str, Any]):
        """处理设备心跳消息"""
        result = await self.engine.heartbeat(device_id, payload)
        
        # 发送响应
        response_topic = f"device/{device_id}/heartbeat_response"
        self.client.publish(response_topic, json.dumps(result))
    
    def connect(self, host: str = "localhost", port: int = 1883):
        """连接MQTT服务器"""
        self.client.connect(host, port, 60)
        self.client.loop_start()


# 主程序
if __name__ == "__main__":
    # 配置日志
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    # 创建并启动API服务器
    server = APIServer(host="0.0.0.0", port=8000)
    
    print("=" * 60)
    print("云边端设备管理服务 - 自驱类需求实现")
    print("=" * 60)
    print(f"API服务器启动: http://localhost:8000")
    print(f"API文档: http://localhost:8000/docs")
    print("=" * 60)
    
    server.run()
