# Cloud-Edge-Device-Managemant

进阶试挑战性综合项目Ⅰ（Linux网络编程）

云边端协同的设备管理

异步数据库 + Redis缓存 + 反向代理服务

## 项目结构

- `device-manager/`：Sanic 设备管理服务，使用 MySQL 与 Redis。
- `rps-server/`：默认代理，单线程 epoll LT，支持 HTTP 流式转发、后端连接复用及 WebSocket。
- `rps-server-minimal/`：独立教学基线，保持一连接一线程的阻塞模型。

主代理的配置兼容说明、构建与测试见 [rps-server/README.md](rps-server/README.md)，实测结果见 [验证记录](rps-server/VALIDATION.md)。

# rps
* cd rps-server
* make
* 可执行文件rps：
    * ./rps start -c [config-path]
    * ./rps stop
* config-path: /config/rps.conf

## 部署
* cd cedm
* docker compose up --build 
* docker compose up -d (后台运行)
* docker-compose.yml中使用了代理服务 \
``
args: 
HTTP_PROXY: ${BUILD_HTTP_PROXY:-}
HTTPS_PROXY: ${BUILD_HTTPS_PROXY:-}
``
\
请创建.env，并将配置写入，示例 \
``
BUILD_HTTP_PROXY=http://192.168.88.1:7890
BUILD_HTTPS_PROXY=http://192.168.88.1:7890
``


### 四个容器
* mysql
* redis
* device-manager
* rps

## 测试
* 创建分组 \
``
curl -X POST http://localhost:8001/groups -H 'Content-Type: application/json' -d '{"group_name": "group001"}'
``

* 创建设备 \
``
curl -X POST http://localhost:8001/devices -H 'Content-Type: application/json' -d '{"device_id": "bike001", "device_type": "BIKE","secret_key": "my_secure_key","group_id": "{}"}'
``

* 列出分组 \
``
curl -X GET http://localhost:8001/groups
``

* 列出设备 \
``
curl -X GET http://localhost:8001/devices
``

* 删除设备 \
``
curl -X DELETE http://localhost:8001/devices/bike001
``

* 修改设备分组 \
``
curl -X PUT http://localhost:8001/devices/bike001 -H 'Content-Type: application/json' -d '{"device_type": "BIKE","group_id": "{}","secret_key": "my_secure_key"}'
``

* 下发指令 \
``
curl -X POST http://localhost:8001/devices/bike001/command -H 'Content-Type: application/json' -d '{"command_type": "LOCK","value": "true"}'
``

* 修改设备状态 \
``
curl -X POST http://localhost:8001/devices/bike001/status -H "Content-Type: application/json" -d '{"status":"OFFLINE","reason":"force shutdown"}'
``