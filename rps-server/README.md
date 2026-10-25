# RPS 单/多线程 epoll 反向代理

C11/Linux epoll LT 实现的 HTTP/1.x、WebSocket 反向代理。`reactor_threads = 1` 时主线程直接处理所有连接；设为 N（2～64）时由主线程接收连接，N 个独立 epoll 工作线程处理网络 I/O。正文仍流式转发，每条连接从接收到关闭始终属于同一个工作线程。

## 快速开始

要求 Linux、支持 C11 的 GCC、GNU Make 和 POSIX threads。自动化测试另需 Python 3 与 curl。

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
./rps-server/rps start -c /tmp/rps-local.conf
```

终端三验证转发并停止本次启动的代理：

```sh
curl -fsS http://127.0.0.1:8001/README.md
./rps-server/rps stop
```

演示后端可在终端一用 Ctrl+C 停止。上述端口须未被占用；已有 RPS 实例时请先选择隔离环境。

前台运行，支持 SIGINT/SIGTERM 停机。信号由主线程通过 signalfd 接收，工作线程通过原子停止标志和 eventfd 被唤醒；不会在信号处理函数中加锁或释放资源。PID 文件仍为 `/tmp/rps.pid`，与教学最小版不能在同一 PID 命名空间同时启动。日志写入工作目录下的 `logs/access.log`。

默认路由 `device-manager:8000` 用于 Docker 网络。本地测试应使用独立配置，指向实际后端；不要修改或停止已有服务来释放端口。

默认 Docker Compose 直接构建本目录，无需覆盖配置：

```sh
# 仓库根目录
docker compose up --build
```

## 模块与状态

| 模块 | 职责 |
| --- | --- |
| `main.c`、`service.c/.h` | 命令、PID、信号、监听、线程启动/退出及连接分配 |
| `reactor.c/.h` | epoll、连接所有权、非阻塞读写、背压、超时和关闭 |
| `protocol.c/.h` | 有界缓冲、HTTP 头解析/改写、增量 CL/chunked 消息边界 |
| `backend_pool.c/.h`、`runtime.h` | 线程私有后端池、全局原子配额、失效检查及空闲回收 |
| `config.c/.h`、`common.h` | 配置、启动时 DNS、最长字符串前缀路由、公共定义 |
| `logger.c/.h` | 加锁输出完整日志，记录 worker 编号；仍为同步日志 |

主线程按“活动＋待接管连接数”选择负载最低的工作线程，相同时轮转。每个工作线程有自己的 FIFO 队列、eventfd 和 epoll。入队前 socket 归主线程，成功入队后归工作线程；队列项总量受全局客户端额度限制。接管每轮最多 64 条，避免新连接饿死已有连接。

```text
main accept → 预留全局额度 → 最低连接数的 worker → 队列＋eventfd
                                                └─ 独立 epoll、连接状态、后端池
```

```text
ACCEPTED → READING_REQUEST → CONNECTING_BACKEND → WRITING_BACKEND
                           ↘ 复用已有后端 ───────↗
         → READING_RESPONSE → WRITING_CLIENT → KEEP_ALIVE → 下一条请求
                            ↘ 101 → TUNNEL
任一错误、断连或停机 → CLOSING → CLOSED
```

`WRITING_BACKEND` 同时增量读取和转发请求正文；`READING_RESPONSE` 同时读取和转发响应。发送队列排空后才完成当前响应，已经缓存的流水请求随后继续处理。

每个连接最多持有四个 64 KiB 缓冲区，不随正文总长度增长。发送积压达到高水位暂停来源读取，降到低水位后恢复；暂停期间不计来源读取超时。每轮最多处理 64 KiB 网络 I/O 或 64 次 accept，避免单连接独占循环。

事件使用注册代号，不直接保存可悬空的对象指针；重新注册更新代号，先 DEL 再关闭，事件批次结束后回收连接对象。后端归还连接池时也先从 epoll 分离。

## 协议与连接池

- 支持 Content-Length 二进制正文、chunked 扩展和 trailers、分片输入、流水请求、HTTP/1.0 与 1.1 keep-alive，单个客户端最多 100 次请求。
- 保留 HEAD/204/304 无正文规则、中间响应、EOF 定界响应、`Expect: 100-continue` 和代理转发头。EOF 定界响应关闭客户端，以明确消息结束。
- HTTP 头上限 32 KiB、64 个字段，单字段及行长使用现有固定限制。正文没有 1 MiB/8 MiB 总量限制，按消息边界流式转发。
- 拒绝重复 Content-Length、TE+CL、重复或不支持的 Transfer-Encoding、非法 chunk framing；仅实现 `chunked` 编码。已开始最终响应后的错误直接断开，不能追加第二个最终响应。
- WebSocket 101 后透明转发字节，不解析帧，不增加空闲断开计时；握手附带数据保留，后端 EOF 前已经收到的尾部数据先排空。客户端断开会关闭对应后端，不提供通用 TCP 半关闭隧道。
- 后端在同一工作线程内按 IPv4 地址和端口复用。不同工作线程不共享或借用 socket；客户端被分配到不同线程时，不保证复用同一条后端 TCP。只有完整、无剩余响应字节且允许持久连接的 HTTP 连接可回池。WebSocket 后端独占、不回池。
- `backend_pool_size` 限制所有线程合计登记的后端数，通过原子配额预留；本地池按需分配条目。某线程无可用连接且全局配额已满时建立临时后端连接，完成后关闭；池中正在使用的连接不会交给第二个请求。空闲池连接每轮非阻塞检查，60 秒回收；关闭或带未预期数据的连接失效。
- 复用前再次检查 socket；若对端恰好在检查后关闭，当前请求失败，不自动重放已经发送的请求，以免重复执行非幂等操作。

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

测试使用真实本地 TCP、临时配置和 mock 后端，包括后端复用、流式大正文、并发、背压、线程数/fd、WebSocket 与停机。超时扩展测试分别验证持续传输超过 30 秒、60 秒空闲池回收，需要额外等待。资源检查和原版对照方法见 [VALIDATION.md](VALIDATION.md)。

`test-multi` 使用单独的 `rps-test` 二进制测试启动失败、交接分配失败和事件循环错误；这些故障注入只在 `RPS_TESTING` 编译时存在，正常 `rps` 不读取故障环境变量。

## 已知限制

这里只保证网络 I/O 非阻塞：DNS 在启动阶段执行，配置、PID、终端与文件日志仍同步，慢磁盘或无人读取的 stdout 可通过日志锁拖慢多个事件循环。连接事件查找和超时扫描使用线性结构，连接池亦采用线性检查；主线程 accept 和队列交接也可能成为瓶颈。线程私有池可能出现空闲容量分布不均，不能把增加线程数等同于线性扩展；不声称适用于无限连接数或所有负载下更高吞吐。

不新增 TLS、HTTP/2、CONNECT、动态 DNS/配置重载、通用 TCP 半关闭或完整 WebSocket 协议校验。`RPS_SERVER_REVIEW.md` 是阻塞版历史复盘，不代表当前实现。


## 贡献与许可证

协作流程见 [根目录贡献说明](../README.md#贡献)与 [AGENTS.md](../AGENTS.md)。架构说明见 [RPS_DESIGN_QA.md](RPS_DESIGN_QA.md)，性能结论以 [验证报告](VALIDATION.md)为准。

本模块随仓库管理；目前仓库未声明开源许可证，见 [许可证说明](../README.md#许可证)。
