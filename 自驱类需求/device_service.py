"""
设备管理服务 - 自驱类需求实现
功能：
1. 设备自注册与发现
2. 设备状态监控与健康管理
3. 智能调度与资源优化
4. 自适应配置管理
5. 边缘节点负载均衡
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, asdict
from enum import Enum
import uuid
import redis
import mqtt
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from collections import defaultdict


class DeviceStatus(Enum):
    """设备状态枚举"""
    ONLINE = "online"
    OFFLINE = "offline"
    MAINTENANCE = "maintenance"
    ERROR = "error"
    IDLE = "idle"
    BUSY = "busy"


class DeviceType(Enum):
    """设备类型枚举"""
    EDGE_NODE = "edge_node"
    IOT_SENSOR = "iot_sensor"
    GATEWAY = "gateway"
    CAMERA = "camera"
    BIKE_LOCK = "bike_lock"
    STATION = "station"


@dataclass
class Device:
    """设备数据模型"""
    device_id: str
    device_type: DeviceType
    status: DeviceStatus
    ip_address: str
    port: int
    location: Dict[str, float]  # {"lat": x, "lng": y}
    capabilities: List[str]  # 设备能力列表
    metadata: Dict[str, Any]  # 额外元数据
    last_heartbeat: datetime
    registered_at: datetime
    load_score: float = 0.0  # 负载评分
    health_score: float = 1.0  # 健康评分
    
    def to_dict(self):
        return {
            **asdict(self),
            'device_type': self.device_type.value,
            'status': self.status.value,
            'last_heartbeat': self.last_heartbeat.isoformat(),
            'registered_at': self.registered_at.isoformat()
        }


@dataclass
class Task:
    """任务数据模型"""
    task_id: str
    task_type: str
    priority: int
    target_device_type: DeviceType
    requirements: Dict[str, Any]
    created_at: datetime
    assigned_device: Optional[str] = None
    status: str = "pending"
    
    def to_dict(self):
        return {
            **asdict(self),
            'created_at': self.created_at.isoformat()
        }


class SelfDrivingEngine:
    """
    自驱引擎核心类
    实现智能调度、资源优化、自愈能力
    """
    
    def __init__(self, redis_client: redis.Redis, mqtt_client: mqtt.Client):
        self.redis = redis_client
        self.mqtt = mqtt_client
        self.devices: Dict[str, Device] = {}
        self.tasks: Dict[str, Task] = {}
        self.executor = ThreadPoolExecutor(max_workers=10)
        
        # 配置参数
        self.heartbeat_timeout = 30  # 心跳超时时间（秒）
        self.load_balancer_threshold = 0.8  # 负载均衡阈值
        self.health_check_interval = 10  # 健康检查间隔（秒）
        
        # 启动自驱任务
        asyncio.create_task(self._start_self_driving_tasks())
    
    async def _start_self_driving_tasks(self):
        """启动自驱任务"""
        tasks = [
            self._health_check_loop(),
            self._load_balancing_loop(),
            self._resource_optimization_loop(),
            self._self_healing_loop()
        ]
        await asyncio.gather(*tasks)
    
    async def register_device(self, device_info: Dict[str, Any]) -> Dict[str, Any]:
        """
        设备自注册
        
        Args:
            device_info: 设备信息字典
            
        Returns:
            注册结果字典
        """
        try:
            device_id = device_info.get('device_id', str(uuid.uuid4()))
            
            # 创建设备对象
            device = Device(
                device_id=device_id,
                device_type=DeviceType(device_info['device_type']),
                status=DeviceStatus.ONLINE,
                ip_address=device_info['ip_address'],
                port=device_info['port'],
                location=device_info.get('location', {}),
                capabilities=device_info.get('capabilities', []),
                metadata=device_info.get('metadata', {}),
                last_heartbeat=datetime.now(),
                registered_at=datetime.now()
            )
            
            # 存储设备信息
            self.devices[device_id] = device
            self.redis.hset(f"device:{device_id}", mapping=device.to_dict())
            
            # 发布设备上线消息
            self.mqtt.publish(
                f"device/{device_id}/online",
                json.dumps(device.to_dict())
            )
            
            logging.info(f"设备注册成功: {device_id}")
            
            return {
                "success": True,
                "device_id": device_id,
                "message": "设备注册成功",
                "assigned_config": await self._get_optimal_config(device)
            }
            
        except Exception as e:
            logging.error(f"设备注册失败: {str(e)}")
            return {"success": False, "message": f"注册失败: {str(e)}"}
    
    async def heartbeat(self, device_id: str, status_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        处理设备心跳
        
        Args:
            device_id: 设备ID
            status_data: 状态数据
            
        Returns:
            响应数据
        """
        if device_id not in self.devices:
            return {"success": False, "message": "设备未注册"}
        
        device = self.devices[device_id]
        device.last_heartbeat = datetime.now()
        
        # 更新设备状态
        if 'status' in status_data:
            device.status = DeviceStatus(status_data['status'])
        
        # 更新负载评分
        if 'load_score' in status_data:
            device.load_score = status_data['load_score']
        
        # 更新健康评分
        if 'health_score' in status_data:
            device.health_score = status_data['health_score']
        
        # 保存到Redis
        self.redis.hset(f"device:{device_id}", mapping=device.to_dict())
        
        # 检查是否需要调整配置
        config_adjustment = await self._check_config_adjustment(device, status_data)
        
        return {
            "success": True,
            "message": "心跳处理成功",
            "config_adjustment": config_adjustment
        }
    
    async def submit_task(self, task_info: Dict[str, Any]) -> Dict[str, Any]:
        """
        提交任务到自驱调度系统
        
        Args:
            task_info: 任务信息
            
        Returns:
            任务提交结果
        """
        try:
            task_id = str(uuid.uuid4())
            task = Task(
                task_id=task_id,
                task_type=task_info['task_type'],
                priority=task_info.get('priority', 1),
                target_device_type=DeviceType(task_info['target_device_type']),
                requirements=task_info.get('requirements', {}),
                created_at=datetime.now()
            )
            
            self.tasks[task_id] = task
            
            # 智能调度：找到最优设备
            optimal_device = await self._find_optimal_device(task)
            
            if optimal_device:
                task.assigned_device = optimal_device.device_id
                task.status = "assigned"
                
                # 通知设备执行任务
                self.mqtt.publish(
                    f"device/{optimal_device.device_id}/task",
                    json.dumps(task.to_dict())
                )
                
                logging.info(f"任务 {task_id} 已分配给设备 {optimal_device.device_id}")
            else:
                logging.warning(f"未找到合适的设备执行任务 {task_id}")
            
            return {
                "success": True,
                "task_id": task_id,
                "assigned_device": task.assigned_device,
                "message": "任务提交成功"
            }
            
        except Exception as e:
            logging.error(f"任务提交失败: {str(e)}")
            return {"success": False, "message": f"任务提交失败: {str(e)}"}
    
    async def _find_optimal_device(self, task: Task) -> Optional[Device]:
        """
        智能调度：找到最优设备
        
        Args:
            task: 任务对象
            
        Returns:
            最优设备或None
        """
        candidates = []
        
        for device in self.devices.values():
            # 检查设备类型匹配
            if device.device_type != task.target_device_type:
                continue
            
            # 检查设备状态
            if device.status not in [DeviceStatus.ONLINE, DeviceStatus.IDLE]:
                continue
            
            # 检查能力匹配
            if not all(req in device.capabilities for req in task.requirements.get('capabilities', [])):
                continue
            
            # 计算综合评分
            score = await self._calculate_device_score(device, task)
            candidates.append((device, score))
        
        if not candidates:
            return None
        
        # 选择评分最高的设备
        candidates.sort(key=lambda x: x[1], reverse=True)
        return candidates[0][0]
    
    async def _calculate_device_score(self, device: Device, task: Task) -> float:
        """
        计算设备综合评分
        
        Args:
            device: 设备对象
            task: 任务对象
            
        Returns:
            综合评分
        """
        # 基础评分
        base_score = 100.0
        
        # 负载因子（负载越低，评分越高）
        load_factor = 1.0 - min(device.load_score, 1.0)
        
        # 健康因子
        health_factor = device.health_score
        
        # 距离因子（基于任务位置）
        distance_factor = 1.0
        if task.requirements.get('location'):
            task_loc = task.requirements['location']
            distance = self._calculate_distance(device.location, task_loc)
            distance_factor = 1.0 / (1.0 + distance / 1000.0)
        
        # 综合评分
        final_score = base_score * load_factor * health_factor * distance_factor
        
        return final_score
    
    def _calculate_distance(self, loc1: Dict[str, float], loc2: Dict[str, float]) -> float:
        """计算两点间距离（米）"""
        # 简化版距离计算（实际应使用Haversine公式）
        lat_diff = loc1.get('lat', 0) - loc2.get('lat', 0)
        lng_diff = loc1.get('lng', 0) - loc2.get('lng', 0)
        return np.sqrt(lat_diff**2 + lng_diff**2) * 111000  # 转换为米
    
    async def _get_optimal_config(self, device: Device) -> Dict[str, Any]:
        """
        获取设备最优配置
        
        Args:
            device: 设备对象
            
        Returns:
            配置字典
        """
        # 基于设备类型和能力的自适应配置
        config = {
            "heartbeat_interval": 10,  # 心跳间隔（秒）
            "report_interval": 60,     # 数据上报间隔（秒）
            "batch_size": 100,         # 批处理大小
            "retry_times": 3,          # 重试次数
            "timeout": 30              # 超时时间（秒）
        }
        
        # 根据设备能力调整配置
        if "high_performance" in device.capabilities:
            config["batch_size"] = 500
            config["report_interval"] = 30
        
        if "battery_powered" in device.capabilities:
            config["heartbeat_interval"] = 30
            config["batch_size"] = 50
        
        return config
    
    async def _check_config_adjustment(self, device: Device, status_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        检查是否需要调整配置
        
        Args:
            device: 设备对象
            status_data: 状态数据
            
        Returns:
            配置调整建议
        """
        adjustments = {}
        
        # 基于负载调整批处理大小
        if device.load_score > 0.8:
            adjustments["batch_size"] = max(10, int(device.metadata.get("batch_size", 100) * 0.8))
        elif device.load_score < 0.3:
            adjustments["batch_size"] = min(500, int(device.metadata.get("batch_size", 100) * 1.2))
        
        # 基于网络状况调整心跳间隔
        if status_data.get("network_latency", 0) > 1000:
            adjustments["heartbeat_interval"] = min(60, int(device.metadata.get("heartbeat_interval", 10) * 1.5))
        
        return adjustments
    
    async def _health_check_loop(self):
        """健康检查循环"""
        while True:
            try:
                current_time = datetime.now()
                offline_devices = []
                
                for device_id, device in self.devices.items():
                    # 检查心跳超时
                    time_since_heartbeat = (current_time - device.last_heartbeat).total_seconds()
                    
                    if time_since_heartbeat > self.heartbeat_timeout:
                        if device.status == DeviceStatus.ONLINE:
                            device.status = DeviceStatus.OFFLINE
                            offline_devices.append(device_id)
                            logging.warning(f"设备离线: {device_id}")
                
                # 发布离线设备通知
                if offline_devices:
                    self.mqtt.publish(
                        "system/devices/offline",
                        json.dumps({"devices": offline_devices, "timestamp": current_time.isoformat()})
                    )
                
                await asyncio.sleep(self.health_check_interval)
                
            except Exception as e:
                logging.error(f"健康检查异常: {str(e)}")
                await asyncio.sleep(self.health_check_interval)
    
    async def _load_balancing_loop(self):
        """负载均衡循环"""
        while True:
            try:
                # 分析各区域负载
                region_load = defaultdict(list)
                
                for device in self.devices.values():
                    if device.status == DeviceStatus.ONLINE:
                        region = device.metadata.get('region', 'default')
                        region_load[region].append(device.load_score)
                
                # 检查是否需要负载均衡
                for region, loads in region_load.items():
                    avg_load = np.mean(loads) if loads else 0
                    
                    if avg_load > self.load_balancer_threshold:
                        await self._trigger_load_balancing(region)
                
                await asyncio.sleep(30)
                
            except Exception as e:
                logging.error(f"负载均衡异常: {str(e)}")
                await asyncio.sleep(30)
    
    async def _trigger_load_balancing(self, region: str):
        """触发负载均衡"""
        logging.info(f"触发区域 {region} 的负载均衡")
        
        # 发布负载均衡指令
        self.mqtt.publish(
            f"system/load_balancing/{region}",
            json.dumps({
                "action": "balance_load",
                "region": region,
                "timestamp": datetime.now().isoformat()
            })
        )
    
    async def _resource_optimization_loop(self):
        """资源优化循环"""
        while True:
            try:
                # 统计资源使用情况
                total_devices = len(self.devices)
                online_devices = sum(1 for d in self.devices.values() if d.status == DeviceStatus.ONLINE)
                avg_load = np.mean([d.load_score for d in self.devices.values()]) if self.devices else 0
                
                # 资源优化决策
                if avg_load < 0.3 and online_devices > 5:
                    # 负载过低，可以休眠部分设备
                    await self._optimize_energy()
                
                await asyncio.sleep(60)
                
            except Exception as e:
                logging.error(f"资源优化异常: {str(e)}")
                await asyncio.sleep(60)
    
    async def _optimize_energy(self):
        """能源优化"""
        logging.info("执行能源优化")
        
        # 选择负载最低的设备进入节能模式
        idle_devices = [
            device for device in self.devices.values()
            if device.status == DeviceStatus.IDLE and device.load_score < 0.2
        ]
        
        for device in idle_devices[:2]:  # 最多2个设备
            self.mqtt.publish(
                f"device/{device.device_id}/energy_save",
                json.dumps({
                    "action": "enable_energy_save",
                    "timestamp": datetime.now().isoformat()
                })
            )
    
    async def _self_healing_loop(self):
        """自愈能力循环"""
        while True:
            try:
                # 检查健康评分低的设备
                unhealthy_devices = [
                    device for device in self.devices.values()
                    if device.health_score < 0.5 and device.status == DeviceStatus.ONLINE
                ]
                
                for device in unhealthy_devices:
                    await self._attempt_self_healing(device)
                
                await asyncio.sleep(45)
                
            except Exception as e:
                logging.error(f"自愈处理异常: {str(e)}")
                await asyncio.sleep(45)
    
    async def _attempt_self_healing(self, device: Device):
        """尝试自愈"""
        logging.info(f"尝试设备自愈: {device.device_id}")
        
        # 发布自愈指令
        self.mqtt.publish(
            f"device/{device.device_id}/self_heal",
            json.dumps({
                "action": "self_diagnosis",
                "timestamp": datetime.now().isoformat()
            })
        )
        
        # 暂时将设备标记为维护状态
        device.status = DeviceStatus.MAINTENANCE
        self.redis.hset(f"device:{device.device_id}", mapping=device.to_dict())


class DeviceAPI:
    """
    设备管理API接口
    提供HTTP API供外部调用
    """
    
    def __init__(self, engine: SelfDrivingEngine):
        self.engine = engine
    
    async def handle_register(self, request_data: Dict[str, Any]) -> Dict[str, Any]:
        """处理设备注册请求"""
        return await self.engine.register_device(request_data)
    
    async def handle_heartbeat(self, device_id: str, request_data: Dict[str, Any]) -> Dict[str, Any]:
        """处理心跳请求"""
        return await self.engine.heartbeat(device_id, request_data)
    
    async def handle_submit_task(self, request_data: Dict[str, Any]) -> Dict[str, Any]:
        """处理任务提交"""
        return await self.engine.submit_task(request_data)
    
    async def get_devices(self, status: Optional[str] = None) -> Dict[str, Any]:
        """获取设备列表"""
        devices = []
        
        for device in self.engine.devices.values():
            if status is None or device.status.value == status:
                devices.append(device.to_dict())
        
        return {
            "success": True,
            "devices": devices,
            "total": len(devices)
        }
    
    async def get_device(self, device_id: str) -> Dict[str, Any]:
        """获取单个设备详情"""
        if device_id not in self.engine.devices:
            return {"success": False, "message": "设备不存在"}
        
        return {
            "success": True,
            "device": self.engine.devices[device_id].to_dict()
        }
    
    async def get_stats(self) -> Dict[str, Any]:
        """获取系统统计信息"""
        devices = self.engine.devices
        
        status_count = {}
        for status in DeviceStatus:
            status_count[status.value] = sum(
                1 for d in devices.values() if d.status == status
            )
        
        avg_load = np.mean([d.load_score for d in devices.values()]) if devices else 0
        avg_health = np.mean([d.health_score for d in devices.values()]) if devices else 0
        
        return {
            "success": True,
            "stats": {
                "total_devices": len(devices),
                "status_distribution": status_count,
                "average_load": round(avg_load, 3),
                "average_health": round(avg_health, 3),
                "pending_tasks": sum(1 for t in self.engine.tasks.values() if t.status == "pending"),
                "active_tasks": sum(1 for t in self.engine.tasks.values() if t.status == "assigned")
            }
        }


# 示例使用
if __name__ == "__main__":
    # 配置日志
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    # 初始化Redis和MQTT客户端（实际使用时需要配置连接参数）
    # redis_client = redis.Redis(host='localhost', port=6379, db=0)
    # mqtt_client = mqtt.Client()
    
    # 创建自驱引擎
    # engine = SelfDrivingEngine(redis_client, mqtt_client)
    
    # 创建API服务
    # api = DeviceAPI(engine)
    
    print("设备管理服务自驱类需求实现已加载")
