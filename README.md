# CEDM · 云边端协同设备管理

面向 Linux 网络编程学习的设备管理系统，使用 C11 反向代理、Python Sanic 异步服务、MySQL 与 Redis，提供设备分组、状态管理、指令下发和 WebSocket 通信。

## 功能与架构

- **设备管理**：设备与分组管理、心跳上报、状态查询和指令下发。
- **异步服务**：Sanic 处理 HTTP/WebSocket 请求，MySQL 保存业务数据，Redis 管理缓存及实时状态。
- **RPS 反向代理**：HTTP/1.x 流式转发、WebSocket 隧道、后端连接复用、背压与超时控制。
- **可配置并发**：默认单线程 epoll；通过 `reactor_threads` 启用多个独立事件循环，每条连接固定归属一个工作线程。
- **教学对照**：保留一连接一线程的最小代理版本，便于比较不同 I/O 模型。

```text
HTTP / WebSocket 客户端
          │ :8001
          ▼
     RPS 反向代理
          │ :8000（容器网络）
          ▼
   Sanic 设备管理服务
          ├── MySQL：业务数据
          └── Redis：缓存与实时状态
```

本项目以教学和实验为目标。多线程收益取决于负载及部署环境，测试方法、性能数据和已知问题见 [验证报告](rps-server/docs/validation.md)。

## 快速开始

### 环境要求

| 用途 | 要求 |
| --- | --- |
| 完整服务栈 | Docker Engine、Docker Compose（支持 `build --print`）、Buildx |
| 本地构建 RPS | Linux、支持 C11 的 GCC、GNU Make、POSIX threads |
| RPS 自动化测试 | Python 3、curl；内存与竞争检查另需 Valgrind |
| 请求示例 | curl |

完整服务栈包含 `rps`、`app`（容器名 `device-manager`）、`mysql`、`redis` 四个服务。业务 Python 依赖见 [requirements.txt](device-manager/requirements.txt)，由镜像构建安装。

### 启动完整服务栈

获取仓库后，在包含 `docker-compose.yml` 的根目录执行：

```sh
docker compose config --quiet
./scripts/build-images.sh
docker compose up -d --no-build
docker compose ps
docker compose logs -f app rps
```

待应用启动完成后，另开终端检查代理及后端：

```sh
curl -fsS http://localhost:8001/
```

正常响应包含 `"status":"running"` 和 `"db_connected":true`。若启动尚未完成，检查 `app`、`mysql`、`redis` 的日志后重试；配置检查成功不代表服务已经就绪。

当前 Compose 映射端口为代理 `8001`、MySQL `33060`、Redis `63790`。应用的 `8000` 端口仅在容器网络中暴露。配置包含开发用数据库凭据，应用默认开启 debug；公开部署前需自行完成凭据、访问控制和部署配置调整。当前 Compose 未声明数据库持久化卷，重要数据应先配置持久化及备份。

暂停本地服务并保留容器：

```sh
docker compose stop
```

### 构建网络与代理

[构建脚本](scripts/build-images.sh)先使用 Compose 解析配置和镜像标签，再调用 Buildx Bake 显式授权 `network.host` 并加载镜像。本机 Compose 5.6.1 / Buildx 0.38.1 的直接 `compose build` 路径曾出现 host entitlement 未获授权错误，因此上述流程将构建与启动分开。参见 [Docker Buildx 授权说明](https://docs.docker.com/reference/cli/docker/buildx/bake/#allow)及 [Compose 对应问题](https://github.com/docker/compose/issues/14345)。

默认 `BUILD_NETWORK=default`。Linux 主机能联网而 Docker 默认构建网络出现 `Temporary failure in name resolution` 时，在根目录不提交的 `.env` 中设置：

```dotenv
BUILD_NETWORK=host
```

这仅改变 Dockerfile `RUN` 阶段的构建网络，运行中的服务仍使用 Compose bridge 网络，指标采集所需的独立容器网络命名空间保持不变。该设置是构建侧的绕行方案，不代表宿主机 Docker bridge 的 DNS/出网问题已经根治。

两个镜像的构建均优先使用 `BUILD_HTTP_PROXY` / `BUILD_HTTPS_PROXY`；未设置或为空时继承当前终端的 `HTTP_PROXY` / `HTTPS_PROXY`。需要单独指定时，将环境可访问的代理写入本地 `.env`，例如：

```dotenv
BUILD_HTTP_PROXY=http://proxy.example.com:7890
BUILD_HTTPS_PROXY=http://proxy.example.com:7890
```

模板见 [.env.example](.env.example)。示例地址必须替换，不要提交实际凭据。默认网络不需要 host 时无需设置 `.env`；要禁用代理，应同时移除相应 BUILD_* 配置及终端代理变量。

构建失败日志中的 `No matching distribution found` 如果出现在反复 DNS 失败之后，先恢复构建网络，不应直接降低依赖版本。

### 仅运行 RPS

不启动业务服务也可以构建和测试代理：

```sh
make -C rps-server
make -C rps-server test
```

本地启动、最小配置及后端准备方式见 [RPS 使用说明](rps-server/README.md#快速开始)。仓库默认配置中的 `device-manager` 是 Docker 网络内服务名，本机运行需要换成实际可访问的后端地址。

## API 示例

以下命令通过 RPS 访问设备管理服务，要求完整服务栈已就绪。

创建分组并查看列表：

```sh
curl -X POST http://localhost:8001/groups \
  -H 'Content-Type: application/json' \
  -d '{"group_name":"demo-group"}'

curl http://localhost:8001/groups
curl http://localhost:8001/devices
```

更多路由及请求字段见 [HTTP 路由实现](device-manager/routes/device_routes.py)，设备 WebSocket 通信见 [WebSocket 服务](device-manager/services/websocket_service.py)。[设备模拟器](device-manager/tests/test_device_simulator.py)需要运行中的服务和相应测试设备，并非独立单元测试。

## 传输指标

[独立 eBPF 采集器](observability/README.md)提供三个发送方向的每连接 TCP 重传次数，默认按连续 5 秒窗口统计，并支持实时本地图表及 schema v2 JSON Lines。第一版面向单机 Docker bridge 部署，需在宿主机以具备 tracing/BPF 权限的用户运行；它不随默认 Compose 自动启动。

## 配置

- 完整服务栈及端口映射：[docker-compose.yml](docker-compose.yml)。
- 代理监听、路由和容量：[rps-server/config/rps.conf](rps-server/config/rps.conf)。
- 代理参数说明与迁移：[RPS 配置](rps-server/README.md#配置)。

`reactor_threads = 1` 表示由主线程直接处理连接；设为 N（2～64）时，采用一个主接收线程和 N 个 epoll 工作线程。客户端、WebSocket 和后端池容量仍按全进程计算。旧 `worker_count` 已移除，保留该配置键会导致启动报错。

## 目录结构

```text
.
├── device-manager/          # Sanic 服务、业务逻辑、存储与设备模拟器
├── rps-server/              # 主代理：可配置单/多线程 epoll
├── rps-server-minimal/      # 教学最小版：一连接一线程
├── observability/           # 主机级 TCP 重传事件采集
├── frontend/                 # 指标可视化前端静态文件
├── docker-compose.yml      # 完整服务栈定义
└── AGENTS.md                # 编码规范、架构边界与协作约定
```

## 测试与性能

从仓库根目录串行执行：

```sh
make -C rps-server test
RPS_TEST_THREADS=2 make -C rps-server test
RPS_TEST_THREADS=4 make -C rps-server test
make -C rps-server test-multi
```

测试覆盖 HTTP/WebSocket、连接复用、并发、背压、容量限制、故障清理和停机。代理使用 `/tmp/rps.pid`；测试前应确保同一 PID 命名空间没有正在运行的 RPS，各版本不要并行测试。

- [主代理验证与性能报告](rps-server/docs/validation.md)：环境、命令、测量结果及限制。
- [主代理架构与协议行为](rps-server/docs/architecture.md)：连接状态、资源所有权及并发设计。
- [最小版说明](rps-server-minimal/README.md)：独立版本的运行与测试方式。

## 模块文档

- [设备管理服务](device-manager/README.md)：业务接口、配置与设备模拟器。
- [主代理](rps-server/README.md)：构建、运行、配置及回归测试。
- [教学最小版](rps-server-minimal/README.md)：阻塞式线程模型与测试。
- [指标采集](observability/README.md)：eBPF 采集、指标口径与验证。
- [可视化前端](frontend/README.md)：页面资源、数据接口与浏览器验收。

## 文档组织

根 README 负责系统介绍、完整部署及文档导航；模块 README 负责各自的运行、配置和测试。深入设计与验证放在对应模块的 `docs/`，性能原始数据保留在 `benchmarks/`。旧版本设计和复盘通过 Git 历史查阅，不在当前文档中重复维护。

## 贡献

提交改动前请阅读 [AGENTS.md](AGENTS.md)，其中包含命名、格式、资源管理、测试和分支约定。

1. 在独立分支进行改动，例如 `feat/<主题>`、`fix/<主题>` 或 `docs/<主题>`。
2. 架构及不兼容配置改动先说明方案；保留与目标无关的模块行为。
3. 执行受影响模块的检查，提交信息使用 `type(scope): 中文说明`。
4. 提交合并请求时说明问题、行为变化、验证结果和已知限制。

报告问题请提供版本或提交号、运行环境、复现步骤及脱敏日志；性能问题还应提供负载和测量方法。请勿提交凭据、`.env`、运行日志或构建产物。

## 许可证

仓库目前未提供 `LICENSE` 文件，尚未声明开源许可证。采用开源项目的文档结构不等于授予代码使用或分发许可；许可证以维护者后续明确声明为准。
