"""
配置文件 - 云边端设备管理服务
"""

import os
from typing import Dict, Any


class Config:
    """配置类"""
    
    # 服务配置
    SERVICE_NAME = "device-management-service"
    SERVICE_VERSION = "1.0.0"
    DEBUG = os.getenv("DEBUG", "False").lower() == "true"
    
    # 服务器配置
    HOST = os.getenv("HOST", "0.0.0.0")
    PORT = int(os.getenv("PORT", "8000"))
    
    # Redis配置
    REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
    REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
    REDIS_DB = int(os.getenv("REDIS_DB", "0"))
    REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", None)
    
    # MQTT配置
    MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
    MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
    MQTT_KEEPALIVE = int(os.getenv("MQTT_KEEPALIVE", "60"))
    MQTT_USERNAME = os.getenv("MQTT_USERNAME", "")
    MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "")
    
    # 自驱引擎配置
    HEARTBEAT_TIMEOUT = int(os.getenv("HEARTBEAT_TIMEOUT", "30"))  # 心跳超时（秒）
    LOAD_BALANCER_THRESHOLD = float(os.getenv("LOAD_BALANCER_THRESHOLD", "0.8"))  # 负载均衡阈值
    HEALTH_CHECK_INTERVAL = int(os.getenv("HEALTH_CHECK_INTERVAL", "10"))  # 健康检查间隔（秒）
    
    # 数据库配置（可选）
    DATABASE_URL = os.getenv("DATABASE_URL", "")
    
    # 监控配置
    METRICS_ENABLED = os.getenv("METRICS_ENABLED", "True").lower() == "true"
    METRICS_PORT = int(os.getenv("METRICS_PORT", "9090"))
    
    # 日志配置
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    
    @classmethod
    def get_redis_config(cls) -> Dict[str, Any]:
        """获取Redis配置"""
        config = {
            "host": cls.REDIS_HOST,
            "port": cls.REDIS_PORT,
            "db": cls.REDIS_DB,
            "decode_responses": True
        }
        
        if cls.REDIS_PASSWORD:
            config["password"] = cls.REDIS_PASSWORD
        
        return config
    
    @classmethod
    def get_mqtt_config(cls) -> Dict[str, Any]:
        """获取MQTT配置"""
        config = {
            "host": cls.MQTT_HOST,
            "port": cls.MQTT_PORT,
            "keepalive": cls.MQTT_KEEPALIVE
        }
        
        if cls.MQTT_USERNAME:
            config["username"] = cls.MQTT_USERNAME
        if cls.MQTT_PASSWORD:
            config["password"] = cls.MQTT_PASSWORD
        
        return config
    
    @classmethod
    def print_config(cls):
        """打印配置信息（用于调试）"""
        print("=" * 60)
        print("设备管理服务配置")
        print("=" * 60)
        print(f"服务名称: {cls.SERVICE_NAME}")
        print(f"服务版本: {cls.SERVICE_VERSION}")
        print(f"调试模式: {cls.DEBUG}")
        print(f"服务地址: {cls.HOST}:{cls.PORT}")
        print(f"Redis: {cls.REDIS_HOST}:{cls.REDIS_PORT}/{cls.REDIS_DB}")
        print(f"MQTT: {cls.MQTT_HOST}:{cls.MQTT_PORT}")
        print(f"心跳超时: {cls.HEARTBEAT_TIMEOUT}s")
        print(f"负载阈值: {cls.LOAD_BALANCER_THRESHOLD}")
        print(f"健康检查间隔: {cls.HEALTH_CHECK_INTERVAL}s")
        print("=" * 60)


# 不同环境的配置
class DevelopmentConfig(Config):
    """开发环境配置"""
    DEBUG = True
    LOG_LEVEL = "DEBUG"


class ProductionConfig(Config):
    """生产环境配置"""
    DEBUG = False
    LOG_LEVEL = "WARNING"


class TestingConfig(Config):
    """测试环境配置"""
    DEBUG = True
    LOG_LEVEL = "DEBUG"
    HEARTBEAT_TIMEOUT = 5  # 测试环境使用更短的超时时间


# 配置工厂
def get_config(env: str = None) -> Config:
    """获取配置对象"""
    if env is None:
        env = os.getenv("ENV", "development").lower()
    
    config_map = {
        "development": DevelopmentConfig,
        "production": ProductionConfig,
        "testing": TestingConfig,
        "test": TestingConfig,
        "dev": DevelopmentConfig,
        "prod": ProductionConfig
    }
    
    config_class = config_map.get(env, DevelopmentConfig)
    return config_class


if __name__ == "__main__":
    # 打印当前配置
    config = get_config()
    config.print_config()
