# 设备管理微服务

基于 Python 3.10 / Sanic 的设备管理服务，提供设备与分组管理、事件记录、WebSocket 设备连接和命令下发。MySQL 保存业务数据，Redis 保存实时状态及连接相关数据。

## 目录

- `app.py`：服务入口、生命周期和健康检查。
- `routes/`：HTTP 路由与请求响应。
- `services/`：业务编排、WebSocket 和离线检查任务。
- `storage/`：MySQL、Redis 访问及表初始化。
- `models/`：设备数据结构。
- `tests/`：依赖真实服务的设备模拟器。

## 部署与运行

完整服务栈使用仓库根目录的 Compose，构建、启动及网络问题处理见[根 README](../README.md#快速开始)。服务名为 `app`，容器名为 `device-manager`。当前 Dockerfile 通过 `python app.py` 启动，不使用 Gunicorn 配置。

独立运行时，在本目录创建环境并安装依赖：

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

启动前准备可访问的 MySQL、已创建的业务数据库及 Redis，并配置下表中的环境变量，再执行 `python app.py`。服务监听 `0.0.0.0:8000`。表由存储层按需初始化，数据库和访问权限需要预先准备。

| 环境变量 | 用途 |
| --- | --- |
| `DB_HOST` | MySQL 主机，默认 `mysql`；端口当前固定为 3306 |
| `DB_USER`、`DB_PASSWORD` | 数据库凭据，应显式设置，不依赖代码中的历史默认值 |
| `DB_NAME` | 已创建的业务数据库名称 |
| `REDIS_HOST`、`REDIS_PORT` | Redis 地址，默认 `localhost:6379` |
| `DEBUG` | 当前通过 `bool()` 转换字符串；`"false"`、`"0"` 仍为真，空字符串才为假，未设置默认开启 |

当前服务会在启动和退出时清理 Redis 的 `device:*`、`lock:*`、`ws:*` 键。手动测试应使用独立 Redis 环境，避免影响其他实例。

## 接口入口

| 接口 | 用途 |
| --- | --- |
| `GET /` | 服务状态与数据库初始化状态 |
| `/devices/`、`/devices/<device_id>` | 设备列表、注册、详情、更新、注销 |
| `/devices/<device_id>/heartbeat`、`/devices/<device_id>/status` | 设备心跳与状态更新 |
| `/devices/<device_id>/events`、`/devices/<device_id>/command` | 事件查询与命令下发 |
| `/groups/`、`/groups/<group_id>` | 分组管理 |
| `/ws/connect` | 设备 WebSocket 连接 |
| `GET /test/proxy` | 检查代理转发头 |

具体方法、字段和错误响应以[路由实现](routes/device_routes.py)及 [WebSocket 实现](services/websocket_service.py)为准。默认 Compose 下浏览器或客户端通过 RPS 的 `http://localhost:8001` 访问。

## 验证

服务启动后，从仓库根目录可执行：

```sh
curl -fsS http://localhost:8001/
curl -fsS http://localhost:8001/devices/
```

设备模拟器需要先注册测试设备，并在脚本中配置 `URI`、`DEVICE_ID` 和 `SECRET_KEY`：

```sh
python3 tests/test_device_simulator.py
```

该脚本会连接运行中的服务并产生业务数据，不是独立单元测试套件，也不能替代完整自动化验证。当前没有单独的业务单元测试套件。

## 部署入口维护

当前维护的容器部署入口为根目录 Compose 和 `scripts/build-images.sh`。
