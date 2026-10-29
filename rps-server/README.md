# RPS 单/多线程 epoll 反向代理

C11/Linux epoll LT 实现的 HTTP/1.x、WebSocket 反向代理。`reactor_threads = 1` 时主线程直接处理所有连接；设为 N（2～64）时由主线程接收连接，N 个独立 epoll 工作线程处理网络 I/O。正文仍流式转发，每条连接从接收到关闭始终属于同一个工作线程。

## 目录结构

```text
rps-server/
├── src/          # C 实现：入口、事件循环、协议、后端池、配置和日志
├── include/      # 项目内部头文件：模块接口、共享类型和测试故障开关
├── config/       # 运行配置示例
├── tests/        # 回归测试和压测脚本
├── docs/         # 架构说明与验证方法
├── benchmarks/   # 正式测量数据；临时输出放在 local/ 下
├── build/        # 生成的程序、对象和依赖文件，Git 忽略
├── logs/         # 运行日志，Git 忽略
├── Makefile      # 本地构建、测试和清理入口
└── Dockerfile    # 容器镜像构建
```

## 快速开始

要求 Linux、支持 C11 的 GCC、GNU Make 和 POSIX threads。自动化测试另需 Python 3 与 curl。

编译产物统一保存在 `build/`：正式程序 `build/rps`、故障注入测试程序 `build/rps-test`、对象文件 `.o` 和头文件依赖 `.d`。该目录已被 Git 忽略；`make clean` 删除该目录，并清理旧版留在模块根目录的编译产物。

在仓库根目录执行：

```sh
make -C rps-server
# 终端一：启动演示后端，仅供本地验证
python3 -m http.server 8000 --bind 127.0.0.1 --directory rps-server
```

终端二从仓库根目录创建本地配置并启动代理：

```sh
cat > /tmp/rps-local.conf <<'CONF'
listen_ip = 127.0.0.1
listen_port = 8001
reactor_threads = 1
route1 = / 127.0.0.1 8000
CONF
./rps-server/build/rps start -c /tmp/rps-local.conf
```

终端三验证转发并停止本次启动的代理：

```sh
curl -fsS http://127.0.0.1:8001/README.md
./rps-server/build/rps stop
```

演示后端可在终端一用 Ctrl+C 停止。上述端口须未被占用；已有 RPS 实例时请先选择隔离环境。

前台运行，支持 SIGINT/SIGTERM 停机。PID 文件仍为 `/tmp/rps.pid`，与教学最小版不能在同一 PID 命名空间同时启动。日志写入工作目录下的 `logs/access.log`。

默认路由 `device-manager:8000` 用于 Docker 网络。本地测试应使用独立配置，指向实际后端；不要修改或停止已有服务来释放端口。

默认 Docker Compose 直接构建本目录，无需覆盖配置：

```sh
# 仓库根目录
./scripts/build-images.sh
docker compose up -d --no-build
```

## 设计文档

模块职责、连接状态、背压、协议边界、后端复用及停机流程见 [架构与协议行为](docs/architecture.md)。

## 配置

| 配置 | 当前含义 |
| --- | --- |
| `listen_ip`、`listen_port`、`routeN` | 原监听及最长字符串前缀路由规则，启动时解析 DNS |
| `reactor_threads` | 默认 1：主线程直接运行；2～64：主接收线程＋N 个事件循环线程；非法值启动报错 |
| `backend_pool_size` | 全进程可登记管理的后端连接数，含使用中和空闲连接；不随线程数倍增 |
| `queue_capacity` | 全进程客户端上限，包含待接管、HTTP、keep-alive 和 WebSocket 连接 |
| `max_websocket_connections` | 全进程 WebSocket 会话上限，原子预留，超限返回 503 |
| `connect_timeout` | 非阻塞后端连接期限，超时返回 504 |

旧 `worker_count` 已移除：结构体、默认宏和解析赋值均不再存在。旧配置若仍包含该键，会明确报错并提示改用 `reactor_threads`，不会把 128 个旧工作线程自动转换成 128 个事件循环。示例保留 `reactor_threads = 1`；需要多线程时显式改成 2 或 4。

活动客户端达到上限时直接关闭新连接，避免为拒绝响应无限分配状态或阻塞循环；不保证这类拒绝返回 HTTP 503。这与原队列满时尝试发送 503 有区别。

HTTP 客户端读取/keep-alive 等待为 15 秒，普通后端读取为 10 秒，发送等待为 5 秒，WebSocket 握手后端读取为 15 秒。超时以实际读写进展及当前事件兴趣计算。WebSocket 隧道不因空闲计时关闭；持续有进展的 HTTP 不受 30 秒总时限约束。

## 测试

```sh
# 仓库根目录；各套件串行运行
make -C rps-server test
RPS_TEST_THREADS=2 make -C rps-server test
RPS_TEST_THREADS=4 make -C rps-server test
make -C rps-server test-multi
RPS_TEST_TIMEOUTS=1 python3 rps-server/tests/test_epoll.py
RPS_TEST_TIMEOUTS=1 python3 rps-server/tests/test_compatibility.py
RPS_TEST_TIMEOUTS=1 make -C rps-server test-multi
```

测试使用真实本地 TCP、临时配置和 mock 后端，包括后端复用、流式大正文、并发、背压、线程数/fd、WebSocket 与停机。超时扩展测试分别验证持续传输超过 30 秒、60 秒空闲池回收，需要额外等待。资源检查和原版对照方法见 [验证报告](docs/validation.md)。

`test-multi` 使用单独的 `build/rps-test` 二进制测试启动失败、交接分配失败和事件循环错误；这些故障注入只在 `RPS_TESTING` 编译时存在，正常 `rps` 不读取故障环境变量。

## 已知限制

这里只保证网络 I/O 非阻塞：DNS 在启动阶段执行，配置、PID、终端与文件日志仍同步，慢磁盘或无人读取的 stdout 可通过日志锁拖慢多个事件循环。连接事件查找和超时扫描使用线性结构，连接池亦采用线性检查；主线程 accept 和队列交接也可能成为瓶颈。线程私有池可能出现空闲容量分布不均，不能把增加线程数等同于线性扩展；不声称适用于无限连接数或所有负载下更高吞吐。

不新增 TLS、HTTP/2、CONNECT、动态 DNS/配置重载、通用 TCP 半关闭或完整 WebSocket 协议校验。

## 贡献与许可证

协作流程见 [根目录贡献说明](../README.md#贡献)与 [AGENTS.md](../AGENTS.md)。架构说明见 [架构与协议行为](docs/architecture.md)，性能结论以 [验证报告](docs/validation.md)为准。

本模块随仓库管理；目前仓库未声明开源许可证，见 [许可证说明](../README.md#许可证)。
