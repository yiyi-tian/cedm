#!/bin/bash
# ----------------------------------------
# 容器部署脚本：完全依赖云效注入的环境变量
# ----------------------------------------

# 从脚本参数获取镜像 URI (来自构建阶段的输出)
IMAGE_URI="crpi-iued8vp5tzuag4o2.cn-beijing.personal.cr.aliyuncs.com/enpos/device-manager:latest"
CONTAINER_NAME="device-manager-app"

if [ -z "$ACR_USER" ] || [ -z "$ACR_PASSWORD" ] || [ -z "$DB_HOST" ] || [ -z "$DB_PASSWORD" ]; then
    echo "❌ 关键环境变量未设置。请检查云效变量配置。"
    exit 1
fi

# 1. ACR 登录
echo "Logging in to ACR..."
echo "$ACR_PASSWORD" | docker login -u "$ACR_USER" --password-stdin crpi-iued8vp5tzuag4o2.cn-beijing.personal.cr.aliyuncs.com

if [ $? -ne 0 ]; then
    echo "❌ Docker login failed. Check ACR_USER and ACR_PASSWORD."
    exit 1
fi

echo "Deploying image: $IMAGE_URI"

# 2. 停止并移除旧容器
docker stop $CONTAINER_NAME || true
docker rm $CONTAINER_NAME || true

# 3. 拉取最新镜像
docker pull $IMAGE_URI

# 检查拉取是否成功
if [ $? -ne 0 ]; then
    echo "❌ Docker pull failed. Check image name and existence in ACR."
    exit 1
fi

# 4. 启动新容器，映射端口，并传入数据库环境变量
docker run -d \
  --name $CONTAINER_NAME \
  --restart always \
  -p 8000:8000 \
  -e DB_HOST="$DB_HOST" \
  -e DB_USER="$DB_USER" \
  -e DB_PASSWORD="$DB_PASSWORD" \
  -e DB_NAME="device_manager_db" \
  "$IMAGE_URI"

echo "Deployment complete. New container $CONTAINER_NAME is running."