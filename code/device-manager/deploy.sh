#!/bin/bash
# ------------------
# 容器部署脚本
# ------------------

# 从环境变量获取镜像信息
IMAGE_URI=$1
CONTAINER_NAME="device-manager-app"

ACR_USERNAME="enPos520" # 现阶段暂时硬编码，后续应改为 $ACR_USERNAME
ACR_PASSWORD="12345zongshe" # 现阶段暂时硬编码，后续应改为 $ACR_PASSWORD

echo "Logging in to ACR..."
docker login -u enPos520 -p 12345zongshe crpi-iued8vp5tzuag4o2.cn-beijing.personal.cr.aliyuncs.com

if [ $? -ne 0 ]; then
    echo "❌ Docker login failed. Exiting deployment."
    exit 1
fi

echo "Deploying image: $IMAGE_URI"

# 数据库配置 (⚠️ 容器外部仍需设置这些变量)
DB_HOST="172.20.178.73" # 如果MariaDB在ECS本地
DB_USER="app_user"
DB_PASSWORD="12345"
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
# 注意：我们将 Gunicorn 服务的 8000 端口映射到容器的 8000 端口
docker run -d \
  --name $CONTAINER_NAME \
  --restart always \
  -p 8000:8000 \
  -e DB_HOST=$DB_HOST \
  -e DB_USER=$DB_USER \
  -e DB_PASSWORD=$DB_PASSWORD \
  -e DB_NAME=$DB_NAME \
  $IMAGE_URI

echo "Deployment complete. New container $CONTAINER_NAME is running."
