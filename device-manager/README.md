# Device Manager

CEDM 第一阶段云端服务。**M1 已验证双 Worker 启动、存活检查及退出。** [任务清单](./TASKS.md) 是进度记录，[本目录开发指南](./AGENTS.md) 说明协作与验证要求。

## 设计资料

|资料|用途|
|---|---|
|[01 系统架构设计](./docs/01-系统架构设计.md)|查看目标目录、模块关系与部署边界|
|[02 接口设计](./docs/02-接口设计.md)|核对 22 个 HTTP 接口和 9 种 WebSocket 消息|
|[03 详细设计](./docs/03-详细设计.md)|追踪会话替换、事务、指令回执与故障恢复|
|[04 数据库设计](./docs/04-数据库设计.md)|查询字段、约束、索引和数据归属|
|[05 开发规范](./docs/05-开发规范.md)|编码、测试、日志及评审要求|
|[init.sql](./sql/init.sql)|在新 MySQL 环境初始化 db_device_manager|

## 数据库准备

确认目标是可用于开发或测试的 MySQL 8.0.16+ 实例，再通过支持 UTF-8 的 MySQL 客户端执行 sql/init.sql。脚本自行创建并选择 db_device_manager，检查目标实例时不能只看客户端当前选中的库。已有同名表不会被自动迁移。

初始化后应有五张表、45 个显式字段、五处逻辑外键，无物理外键和自增主键。应用显式提供雪花 ID。完整验收条件见数据库设计第 7 节。

## 计划运行方式

|入口|职责|
|---|---|
|app.main|Sanic HTTP 与 WebSocket 服务，默认 2 个 Worker，可调为 4 个|
|app.tasks.main|独立 asyncio 后台进程，单副本，无对外端口|

部署时共用镜像，分别运行 cedm-device-manager 和 cedm-background。Redis 提供连接路由、状态快照和进程通知。MySQL 保存业务记录。服务内部端口规划为 8000，外部经 HTTPS 和 WSS 访问。

## M1 本地运行

Windows 工作区为源码主副本，通过 SCP 单向同步源码和依赖清单至 VMware Ubuntu 的 ~/cedm/device-manager，保留虚拟机本地 .venv。验证环境为 Ubuntu 24.04、Python 3.12.3。在服务目录执行，已有虚拟环境时跳过第一行。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip check
.venv/bin/python -m pytest -q
.venv/bin/python -m sanic app.main:create_app --factory --workers 2 --host 127.0.0.1 --port 8000
```

在 Ubuntu 另一个终端执行 `curl http://127.0.0.1:8000/health`，应返回 HTTP 200 和 data.status 为 ok。该探针只表示进程存活，不计入 22 个业务端点。M1 直接使用 CLI 参数，.env.example 仅为后续配置模板。未接入 MySQL、Redis 或业务认证。测试使用动态回环端口，等待两个 Worker 就绪后发送请求和 SIGTERM。单进程模式退出仍待复查。
