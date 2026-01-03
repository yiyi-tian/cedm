"""
部署脚本 - 云边端设备管理服务
支持多种部署方式和环境配置
"""

import os
import sys
import subprocess
import json
import yaml
from pathlib import Path
from typing import Dict, Any, Optional
import logging


class DeploymentManager:
    """部署管理器"""
    
    def __init__(self, config_file: str = "deploy_config.yaml"):
        self.config_file = config_file
        self.config = self._load_config()
        self.setup_logging()
    
    def setup_logging(self):
        """设置日志"""
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
        )
        self.logger = logging.getLogger(__name__)
    
    def _load_config(self) -> Dict[str, Any]:
        """加载部署配置"""
        default_config = {
            "project_name": "device-management-service",
            "environments": {
                "development": {
                    "replicas": 1,
                    "resources": {
                        "cpu": "500m",
                        "memory": "512Mi"
                    }
                },
                "production": {
                    "replicas": 3,
                    "resources": {
                        "cpu": "2000m",
                        "memory": "2Gi"
                    }
                }
            },
            "services": {
                "redis": {
                    "enabled": True,
                    "persistence": True
                },
                "mqtt": {
                    "enabled": True,
                    "port": 1883
                },
                "monitoring": {
                    "enabled": False
                }
            }
        }
        
        if os.path.exists(self.config_file):
            with open(self.config_file, 'r', encoding='utf-8') as f:
                user_config = yaml.safe_load(f)
                # 合并配置
                default_config.update(user_config)
        
        return default_config
    
    def run_command(self, command: str, check: bool = True) -> tuple:
        """运行Shell命令"""
        self.logger.info(f"执行命令: {command}")
        
        try:
            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                check=check
            )
            
            if result.stdout:
                self.logger.info(f"输出: {result.stdout}")
            
            return result.returncode, result.stdout, result.stderr
            
        except subprocess.CalledProcessError as e:
            self.logger.error(f"命令执行失败: {e}")
            self.logger.error(f"错误输出: {e.stderr}")
            raise
    
    def check_prerequisites(self):
        """检查前置条件"""
        self.logger.info("检查前置条件...")
        
        # 检查Docker
        try:
            self.run_command("docker --version")
            self.logger.info("✓ Docker已安装")
        except:
            self.logger.error("✗ Docker未安装")
            return False
        
        # 检查Docker Compose
        try:
            self.run_command("docker-compose --version")
            self.logger.info("✓ Docker Compose已安装")
        except:
            self.logger.error("✗ Docker Compose未安装")
            return False
        
        # 检查端口占用
        required_ports = [8000, 6379, 1883]
        for port in required_ports:
            try:
                self.run_command(f"lsof -i :{port}", check=False)
                self.logger.warning(f"⚠ 端口 {port} 可能已被占用")
            except:
                self.logger.info(f"✓ 端口 {port} 可用")
        
        return True
    
    def build_image(self, tag: str = "latest"):
        """构建Docker镜像"""
        self.logger.info(f"构建Docker镜像: {tag}")
        
        command = f"docker build -t {self.config['project_name']}:{tag} ."
        self.run_command(command)
        
        self.logger.info("Docker镜像构建完成")
    
    def deploy_with_compose(self, env: str = "development"):
        """使用Docker Compose部署"""
        self.logger.info(f"使用Docker Compose部署到 {env} 环境")
        
        # 设置环境变量
        os.environ["ENV"] = env
        
        # 启动服务
        command = "docker-compose up -d"
        self.run_command(command)
        
        self.logger.info("部署完成")
    
    def deploy_with_k8s(self, env: str = "production"):
        """使用Kubernetes部署"""
        self.logger.info(f"使用Kubernetes部署到 {env} 环境")
        
        # 生成Kubernetes配置
        k8s_config = self.generate_k8s_config(env)
        
        # 保存配置文件
        k8s_file = f"k8s-{env}.yaml"
        with open(k8s_file, 'w', encoding='utf-8') as f:
            yaml.dump_all(k8s_config, f, default_flow_style=False)
        
        self.logger.info(f"Kubernetes配置已保存到: {k8s_file}")
        
        # 应用配置
        self.run_command(f"kubectl apply -f {k8s_file}")
        
        self.logger.info("Kubernetes部署完成")
    
    def generate_k8s_config(self, env: str) -> list:
        """生成Kubernetes配置"""
        env_config = self.config["environments"][env]
        
        configs = []
        
        # Namespace
        namespace = {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": self.config["project_name"],
                "labels": {
                    "name": self.config["project_name"]
                }
            }
        }
        configs.append(namespace)
        
        # ConfigMap
        configmap = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": f"{self.config['project_name']}-config",
                "namespace": self.config["project_name"]
            },
            "data": {
                "ENV": env,
                "LOG_LEVEL": "INFO",
                "REDIS_HOST": "redis-service",
                "MQTT_HOST": "mqtt-service"
            }
        }
        configs.append(configmap)
        
        # Deployment
        deployment = {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": self.config["project_name"],
                "namespace": self.config["project_name"],
                "labels": {
                    "app": self.config["project_name"]
                }
            },
            "spec": {
                "replicas": env_config["replicas"],
                "selector": {
                    "matchLabels": {
                        "app": self.config["project_name"]
                    }
                },
                "template": {
                    "metadata": {
                        "labels": {
                            "app": self.config["project_name"]
                        }
                    },
                    "spec": {
                        "containers": [{
                            "name": self.config["project_name"],
                            "image": f"{self.config['project_name']}:latest",
                            "ports": [{
                                "containerPort": 8000
                            }],
                            "envFrom": [{
                                "configMapRef": {
                                    "name": f"{self.config['project_name']}-config"
                                }
                            }],
                            "resources": {
                                "requests": env_config["resources"],
                                "limits": env_config["resources"]
                            },
                            "livenessProbe": {
                                "httpGet": {
                                    "path": "/api/v1/health",
                                    "port": 8000
                                },
                                "initialDelaySeconds": 30,
                                "periodSeconds": 10
                            },
                            "readinessProbe": {
                                "httpGet": {
                                    "path": "/api/v1/health",
                                    "port": 8000
                                },
                                "initialDelaySeconds": 5,
                                "periodSeconds": 5
                            }
                        }]
                    }
                }
            }
        }
        configs.append(deployment)
        
        # Service
        service = {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": f"{self.config['project_name']}-service",
                "namespace": self.config["project_name"]
            },
            "spec": {
                "selector": {
                    "app": self.config["project_name"]
                },
                "ports": [{
                    "protocol": "TCP",
                    "port": 80,
                    "targetPort": 8000
                }],
                "type": "LoadBalancer"
            }
        }
        configs.append(service)
        
        return configs
    
    def deploy_redis(self):
        """部署Redis"""
        self.logger.info("部署Redis...")
        
        redis_config = {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": "redis",
                "namespace": self.config["project_name"]
            },
            "spec": {
                "selector": {
                    "matchLabels": {
                        "app": "redis"
                    }
                },
                "template": {
                    "metadata": {
                        "labels": {
                            "app": "redis"
                        }
                    },
                    "spec": {
                        "containers": [{
                            "name": "redis",
                            "image": "redis:7-alpine",
                            "ports": [{
                                "containerPort": 6379
                            }],
                            "volumeMounts": [{
                                "name": "redis-storage",
                                "mountPath": "/data"
                            }]
                        }],
                        "volumes": [{
                            "name": "redis-storage",
                            "persistentVolumeClaim": {
                                "claimName": "redis-pvc"
                            }
                        }]
                    }
                }
            }
        }
        
        # 保存并应用
        with open("redis-k8s.yaml", 'w', encoding='utf-8') as f:
            yaml.dump(redis_config, f, default_flow_style=False)
        
        self.run_command("kubectl apply -f redis-k8s.yaml")
    
    def deploy_mqtt(self):
        """部署MQTT"""
        self.logger.info("部署MQTT...")
        
        mqtt_config = {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": "mqtt",
                "namespace": self.config["project_name"]
            },
            "spec": {
                "selector": {
                    "matchLabels": {
                        "app": "mqtt"
                    }
                },
                "template": {
                    "metadata": {
                        "labels": {
                            "app": "mqtt"
                        }
                    },
                    "spec": {
                        "containers": [{
                            "name": "mqtt",
                            "image": "eclipse-mosquitto:2.0",
                            "ports": [{
                                "containerPort": 1883
                            }]
                        }]
                    }
                }
            }
        }
        
        # 保存并应用
        with open("mqtt-k8s.yaml", 'w', encoding='utf-8') as f:
            yaml.dump(mqtt_config, f, default_flow_style=False)
        
        self.run_command("kubectl apply -f mqtt-k8s.yaml")
    
    def health_check(self):
        """健康检查"""
        self.logger.info("执行健康检查...")
        
        # 检查服务状态
        try:
            self.run_command("docker-compose ps")
            self.logger.info("✓ Docker Compose服务运行正常")
        except:
            self.logger.error("✗ Docker Compose服务异常")
            return False
        
        # 检查API
        try:
            import requests
            response = requests.get("http://localhost:8000/api/v1/health", timeout=5)
            if response.status_code == 200:
                self.logger.info("✓ API服务运行正常")
            else:
                self.logger.error(f"✗ API服务异常: {response.status_code}")
                return False
        except Exception as e:
            self.logger.error(f"✗ API服务连接失败: {str(e)}")
            return False
        
        return True
    
    def logs(self, service: str = None):
        """查看日志"""
        if service:
            command = f"docker-compose logs -f {service}"
        else:
            command = "docker-compose logs -f"
        
        self.run_command(command)
    
    def scale(self, service: str, replicas: int):
        """扩缩容"""
        self.logger.info(f"将 {service} 扩容到 {replicas} 个实例")
        
        command = f"docker-compose up -d --scale {service}={replicas}"
        self.run_command(command)
        
        self.logger.info("扩缩容完成")
    
    def rollback(self, version: str = "latest"):
        """回滚到指定版本"""
        self.logger.info(f"回滚到版本: {version}")
        
        # 重新部署指定版本
        self.build_image(version)
        self.deploy_with_compose()
        
        self.logger.info("回滚完成")
    
    def cleanup(self):
        """清理资源"""
        self.logger.info("清理资源...")
        
        # 停止服务
        self.run_command("docker-compose down")
        
        # 清理镜像
        self.run_command(f"docker rmi {self.config['project_name']}:latest", check=False)
        
        # 清理数据卷
        self.run_command("docker volume prune -f", check=False)
        
        self.logger.info("资源清理完成")


def main():
    """主程序"""
    import argparse
    
    parser = argparse.ArgumentParser(description="云边端设备管理服务部署工具")
    parser.add_argument("action", choices=[
        "check", "build", "deploy", "k8s-deploy", "health", "logs", 
        "scale", "rollback", "cleanup"
    ], help="部署操作")
    parser.add_argument("--env", default="development", help="部署环境")
    parser.add_argument("--service", help="服务名称")
    parser.add_argument("--replicas", type=int, help="实例数量")
    parser.add_argument("--version", default="latest", help="版本标签")
    
    args = parser.parse_args()
    
    # 配置日志
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    print("=" * 60)
    print("云边端设备管理服务部署工具")
    print("=" * 60)
    
    manager = DeploymentManager()
    
    try:
        if args.action == "check":
            manager.check_prerequisites()
        
        elif args.action == "build":
            manager.build_image(args.version)
        
        elif args.action == "deploy":
            if manager.check_prerequisites():
                manager.build_image(args.version)
                manager.deploy_with_compose(args.env)
        
        elif args.action == "k8s-deploy":
            manager.deploy_with_k8s(args.env)
        
        elif args.action == "health":
            manager.health_check()
        
        elif args.action == "logs":
            manager.logs(args.service)
        
        elif args.action == "scale":
            if args.service and args.replicas:
                manager.scale(args.service, args.replicas)
            else:
                print("请指定--service和--replicas参数")
        
        elif args.action == "rollback":
            manager.rollback(args.version)
        
        elif args.action == "cleanup":
            manager.cleanup()
        
        print("=" * 60)
        print("操作完成")
        print("=" * 60)
        
    except Exception as e:
        print(f"操作失败: {str(e)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
