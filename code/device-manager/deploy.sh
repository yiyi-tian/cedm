#!/bin/bash
# ------------------
# 容器部署脚本
# ------------------

# 镜像 URI 已经硬编码在脚本内部 (解决上一个变量传递问题)
IMAGE_URI="crpi-iued8vp5tzuag4o2.cn-beijing.personal.cr.aliyuncs.com/enpos/device-manager:latest"
CONTAINER_NAME="device-manager-app"

# 从云效注入的环境变量中获取 ACR 凭证
ACR_USERNAME="$ACR_USER" 
ACR_PASSWORD="$ACR_PASSWORD" 
ACR_REGISTRY="crpi-iued8vp5tzuag4o2.cn-beijing.personal.cr.aliyuncs.com" # 注册表地址

# 检查 ACR 变量是否存在
if [ -z "$ACR_USERNAME" ] || [ -z "$ACR_PASSWORD" ]; then
    echo "❌ ACR 认证变量 (\$ACR_USER 或 \$ACR_PASSWORD) 未在主机部署任务中设置/导出。"
    exit 1
fi

echo "Logging in to ACR..."
# 使用标准输入方式传递密码，更安全，且兼容性更好
echo "$ACR_PASSWORD" | docker login -u "$ACR_USERNAME" --password-stdin $ACR_REGISTRY

if [ $? -ne 0 ]; then
    echo "❌ Docker login failed. 请检查 ACR 凭证是否正确或已过期。"
    exit 1
fi

echo "Deploying image: $IMAGE_URI"

# 数据库配置 (使用云效注入的环境变量)
DB_HOST="$DB_HOST" 
DB_USER="$DB_USER"
DB_PASSWORD="$DB_PASSWORD"
DB_NAME="device_manager_db"

echo "Deploying image: $IMAGE_URI"

# 1. 停止并移除旧容器
docker stop $CONTAINER_NAME || true
docker rm $CONTAINER_NAME || true

# 2. 拉取最新镜像
docker pull $IMAGE_URI

# 检查拉取是否成功
if [ $? -ne 0 ]; then
    echo "❌ Docker pull failed. Check image name and existence."
    exit 1
fi

# 3. 启动新容器，映射端口，并传入数据库环境变量
docker run -d \
  --name $CONTAINER_NAME \
  --restart always \
  -p 8000:8000 \
  -e DB_HOST="$DB_HOST" \
  -e DB_USER="$DB_USER" \
  -e DB_PASSWORD="$DB_PASSWORD" \
  -e DB_NAME="$DB_NAME" \
  $IMAGE_URI

echo "Deployment complete. New container $CONTAINER_NAME is running."