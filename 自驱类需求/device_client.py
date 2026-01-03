"""
设备客户端示例 - 模拟云边端场景中的设备
支持设备自注册、心跳、任务执行等功能
"""

import asyncio
import json
import logging
import random
import time
from datetime import datetime
from typing import Dict, Any, Optional
import uuid
import aiohttp
import paho.mqtt.client as mqtt


class SimulatedDevice:
    """模拟设备类"""
    
    def __init__(
        self,
        device_type: str,
        api_base_url: str = "http://localhost:8000/api/v1",
        mqtt_host: str = "localhost",
        mqtt_port: int = 1883
    ):
        self.device_id = str(uuid.uuid4())
        self.device_type = device_type
        self.api_base_url = api_base_url
        self.mqtt_host = mqtt_host
        self.mqtt_port = mqtt_port
        
        # 设备状态
        self.status = "online"
        self.load_score = 0.0
        self.health_score = 1.0
        self.location = self._generate_location()
        self.capabilities = self._get_capabilities()
        self.config = {}
        
        # 网络状态
        self.network_latency = random.randint(10, 100)
        
        # 初始化MQTT客户端
        self.mqtt_client = mqtt.Client()
        self._setup_mqtt()
        
        logging.info(f"模拟设备创建: {self.device_id} ({device_type})")
    
    def _generate_location(self) -> Dict[str, float]:
        """生成随机位置（北京区域）"""
        return {
            "lat": 39.9 + random.uniform(-0.1, 0.1),
            "lng": 116.4 + random.uniform(-0.1, 0.1)
        }
    
    def _get_capabilities(self) -> list:
        """根据设备类型获取能力列表"""
        capability_map = {
            "edge_node": ["computing", "storage", "ai_inference", "high_performance"],
            "iot_sensor": ["temperature", "humidity", "pressure", "battery_powered"],
            "gateway": ["protocol_translation", "data_aggregation", "edge_routing"],
            "camera": ["video_capture", "ai_analysis", "night_vision"],
            "bike_lock": ["lock_control", "gps_tracking", "qr_scanning", "battery_powered"],
            "station": ["bike_docking", "payment_system", "solar_power"]
        }
        return capability_map.get(self.device_type, [])
    
    def _setup_mqtt(self):
        """设置MQTT回调"""
        
        def on_connect(client, userdata, flags, rc):
            if rc == 0:
                logging.info(f"设备 {self.device_id} MQTT连接成功")
                # 订阅相关主题
                client.subscribe(f"device/{self.device_id}/+")
            else:
                logging.error(f"设备 {self.device_id} MQTT连接失败: {rc}")
        
        def on_message(client, userdata, msg):
            try:
                payload = json.loads(msg.payload.decode())
                self._handle_mqtt_message(msg.topic, payload)
            except Exception as e:
                logging.error(f"处理MQTT消息失败: {str(e)}")
        
        self.mqtt_client.on_connect = on_connect
        self.mqtt_client.on_message = on_message
    
    def _handle_mqtt_message(self, topic: str, payload: Dict[str, Any]):
        """处理MQTT消息"""
        logging.info(f"设备 {self.device_id} 收到消息: {topic}")
        
        if "task" in topic:
            # 处理任务分配
            asyncio.create_task(self._execute_task(payload))
        
        elif "command" in topic:
            # 处理控制命令
            self._handle_command(payload.get("command", {}))
        
        elif "config" in topic:
            # 处理配置更新
            self._update_config(payload.get("config", {}))
    
    async def _execute_task(self, task_info: Dict[str, Any]):
        """执行任务"""
        task_id = task_info.get("task_id", "unknown")
        task_type = task_info.get("task_type", "unknown")
        
        logging.info(f"设备 {self.device_id} 开始执行任务 {task_id} ({task_type})")
        
        # 模拟任务执行
        self.load_score = min(1.0, self.load_score + 0.3)
        
        # 根据任务类型模拟不同的执行时间
        execution_time = random.randint(5, 30)
        await asyncio.sleep(execution_time)
        
        # 任务完成，更新状态
        self.load_score = max(0.0, self.load_score - 0.3)
        
        # 上报任务结果
        result = {
            "task_id": task_id,
            "device_id": self.device_id,
            "status": "completed",
            "execution_time": execution_time,
            "result": f"任务 {task_id} 执行完成",
            "timestamp": datetime.now().isoformat()
        }
        
        self.mqtt_client.publish(f"device/{self.device_id}/task_result", json.dumps(result))
        
        logging.info(f"设备 {self.device_id} 完成任务 {task_id}")
    
    def _handle_command(self, command: Dict[str, Any]):
        """处理控制命令"""
        action = command.get("action")
        
        if action == "reboot":
            logging.info(f"设备 {self.device_id} 收到重启命令")
            self.status = "rebooting"
            # 模拟重启
            asyncio.create_task(self._simulate_reboot())
        
        elif action == "update_config":
            config = command.get("config", {})
            self._update_config(config)
        
        elif action == "reset":
            logging.info(f"设备 {self.device_id} 收到重置命令")
            self.load_score = 0.0
            self.health_score = 1.0
    
    def _update_config(self, config: Dict[str, Any]):
        """更新设备配置"""
        self.config.update(config)
        logging.info(f"设备 {self.device_id} 配置已更新: {config}")
    
    async def _simulate_reboot(self):
        """模拟设备重启"""
        await asyncio.sleep(5)
        self.status = "online"
        self.health_score = 1.0
        logging.info(f"设备 {self.device_id} 重启完成")
    
    async def register(self) -> bool:
        """设备自注册"""
        try:
            async with aiohttp.ClientSession() as session:
                register_data = {
                    "device_type": self.device_type,
                    "ip_address": f"192.168.1.{random.randint(1, 254)}",
                    "port": 8080,
                    "location": self.location,
                    "capabilities": self.capabilities,
                    "metadata": {
                        "firmware_version": "1.0.0",
                        "hardware_model": f"Model-{self.device_type}",
                        "region": f"region-{random.randint(1, 5)}"
                    }
                }
                
                async with session.post(
                    f"{self.api_base_url}/devices/register",
                    json=register_data
                ) as response:
                    if response.status == 200:
                        result = await response.json()
                        if result.get("success"):
                            self.config = result.get("assigned_config", {})
                            logging.info(f"设备 {self.device_id} 注册成功")
                            return True
                        else:
                            logging.error(f"设备 {self.device_id} 注册失败: {result.get('message')}")
                    else:
                        logging.error(f"设备 {self.device_id} 注册请求失败: {response.status}")
            
            return False
            
        except Exception as e:
            logging.error(f"设备 {self.device_id} 注册异常: {str(e)}")
            return False
    
    async def send_heartbeat(self) -> bool:
        """发送心跳"""
        try:
            # 模拟状态变化
            self._simulate_status_change()
            
            heartbeat_data = {
                "status": self.status,
                "load_score": self.load_score,
                "health_score": self.health_score,
                "network_latency": self.network_latency,
                "metadata": {
                    "cpu_usage": random.uniform(10, 80),
                    "memory_usage": random.uniform(20, 70),
                    "temperature": random.uniform(30, 60)
                }
            }
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{self.api_base_url}/devices/{self.device_id}/heartbeat",
                    json=heartbeat_data
                ) as response:
                    if response.status == 200:
                        result = await response.json()
                        
                        # 处理配置调整建议
                        config_adjustment = result.get("config_adjustment", {})
                        if config_adjustment:
                            self._update_config(config_adjustment)
                        
                        return True
                    else:
                        logging.warning(f"设备 {self.device_id} 心跳失败: {response.status}")
            
            return False
            
        except Exception as e:
            logging.error(f"设备 {self.device_id} 心跳异常: {str(e)}")
            return False
    
    def _simulate_status_change(self):
        """模拟状态变化"""
        # 随机改变负载
        self.load_score += random.uniform(-0.1, 0.1)
        self.load_score = max(0.0, min(1.0, self.load_score))
        
        # 随机改变健康度
        self.health_score += random.uniform(-0.05, 0.02)
        self.health_score = max(0.0, min(1.0, self.health_score))
        
        # 随机改变网络延迟
        self.network_latency += random.uniform(-10, 20)
        self.network_latency = max(1, min(500, self.network_latency))
        
        # 小概率出现故障
        if random.random() < 0.001:  # 0.1% 概率
            self.status = "error"
            self.health_score = 0.2
            logging.warning(f"设备 {self.device_id} 出现故障")
        
        # 故障恢复
        elif self.status == "error" and random.random() < 0.1:  # 10% 概率恢复
            self.status = "online"
            self.health_score = 0.8
            logging.info(f"设备 {self.device_id} 故障恢复")
    
    async def start(self):
        """启动设备"""
        # 连接MQTT
        self.mqtt_client.connect(self.mqtt_host, self.mqtt_port, 60)
        self.mqtt_client.loop_start()
        
        # 注册设备
        if await self.register():
            logging.info(f"设备 {self.device_id} 启动完成")
            
            # 开始心跳循环
            await self._heartbeat_loop()
        else:
            logging.error(f"设备 {self.device_id} 启动失败")
    
    async def _heartbeat_loop(self):
        """心跳循环"""
        heartbeat_interval = self.config.get("heartbeat_interval", 10)
        
        while True:
            try:
                await self.send_heartbeat()
                await asyncio.sleep(heartbeat_interval)
            except Exception as e:
                logging.error(f"设备 {self.device_id} 心跳循环异常: {str(e)}")
                await asyncio.sleep(heartbeat_interval)


class DeviceSimulator:
    """设备模拟器 - 管理多个模拟设备"""
    
    def __init__(
        self,
        device_count: int = 10,
        api_base_url: str = "http://localhost:8000/api/v1",
        mqtt_host: str = "localhost",
        mqtt_port: int = 1883
    ):
        self.device_count = device_count
        self.api_base_url = api_base_url
        self.mqtt_host = mqtt_host
        self.mqtt_port = mqtt_port
        self.devices: list[SimulatedDevice] = []
    
    def create_devices(self):
        """创建设备"""
        device_types = ["edge_node", "iot_sensor", "gateway", "camera", "bike_lock", "station"]
        
        for i in range(self.device_count):
            device_type = random.choice(device_types)
            device = SimulatedDevice(
                device_type=device_type,
                api_base_url=self.api_base_url,
                mqtt_host=self.mqtt_host,
                mqtt_port=self.mqtt_port
            )
            self.devices.append(device)
            
            logging.info(f"创建设备 {i+1}/{self.device_count}: {device.device_id}")
    
    async def start_all(self):
        """启动所有设备"""
        self.create_devices()
        
        logging.info(f"启动 {len(self.devices)} 个模拟设备...")
        
        # 并行启动所有设备
        tasks = [device.start() for device in self.devices]
        await asyncio.gather(*tasks)
    
    def get_stats(self) -> Dict[str, Any]:
        """获取模拟器统计信息"""
        device_stats = {}
        
        for device in self.devices:
            if device.device_type not in device_stats:
                device_stats[device.device_type] = {
                    "count": 0,
                    "status": {},
                    "avg_load": 0,
                    "avg_health": 0
                }
            
            stats = device_stats[device.device_type]
            stats["count"] += 1
            
            if device.status not in stats["status"]:
                stats["status"][device.status] = 0
            stats["status"][device.status] += 1
            
            stats["avg_load"] += device.load_score
            stats["avg_health"] += device.health_score
        
        # 计算平均值
        for device_type, stats in device_stats.items():
            if stats["count"] > 0:
                stats["avg_load"] /= stats["count"]
                stats["avg_health"] /= stats["count"]
        
        return device_stats


# 主程序
async def main():
    """主程序"""
    # 配置日志
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    print("=" * 60)
    print("云边端设备模拟器")
    print("=" * 60)
    print("开始模拟设备行为...")
    print("=" * 60)
    
    # 创建设备模拟器
    simulator = DeviceSimulator(
        device_count=20,  # 模拟20个设备
        api_base_url="http://localhost:8000/api/v1",
        mqtt_host="localhost",
        mqtt_port=1883
    )
    
    try:
        # 启动模拟器
        await simulator.start_all()
    except KeyboardInterrupt:
        print("\n收到退出信号，停止模拟...")
    except Exception as e:
        print(f"模拟器异常: {str(e)}")
    finally:
        print("=" * 60)
        print("模拟结束")
        print("=" * 60)
        stats = simulator.get_stats()
        for device_type, stat in stats.items():
            print(f"{device_type}: {stat['count']} 个设备")
            print(f"  状态分布: {stat['status']}")
            print(f"  平均负载: {stat['avg_load']:.3f}")
            print(f"  平均健康度: {stat['avg_health']:.3f}")


if __name__ == "__main__":
    asyncio.run(main())
