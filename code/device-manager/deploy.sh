#!/bin/bash
set -e

# ----------------------------------------
# 容器部署脚本（云效 + ECS 标准版）
# ----------------------------------------

IMAGE_URI="crpi-iued8vp5tzuag4o2.cn-beijing.personal.cr.aliyuncs.com/enpos/device-manager:latest"
CONTAINER_NAME="device-manager-app"
ACR_REGISTRY="crpi-iued8vp5tzuag4o2.cn-beijing.personal.cr.aliyuncs.com"

# 校验变量
for var in ACR_USER ACR_PASSWORD DB_HOST DB_USER DB_PASSWORD; do
  if [ -z "${!var}" ]; then
    echo "❌ 环境变量 $var 未设置"
    exit 1
  fi
done

echo "🔐 Login to ACR..."
echo "$ACR_PASSWORD" | docker login \
  -u "$ACR_USER" \
  --password-stdin \
  "$ACR_REGISTRY"

echo "📦 Pull image: $IMAGE_URI"
docker pull "$IMAGE_URI"

echo "🛑 Stop old container..."
docker stop "$CONTAINER_NAME" || true
docker rm "$CONTAINER_NAME" || true

echo "🚀 Start new container..."
docker run -d \
  --name "$CONTAINER_NAME" \
  --restart always \
  -p 8000:8000 \
  -e DB_HOST="$DB_HOST" \
  -e DB_USER="$DB_USER" \
  -e DB_PASSWORD="$DB_PASSWORD" \
  -e DB_NAME="device_manager_db" \
  "$IMAGE_URI"

echo "✅ Deployment finished successfully"
