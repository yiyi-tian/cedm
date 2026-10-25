# RPS 单线程 epoll 反向代理

C11/Linux epoll LT 实现的 HTTP/1.x、WebSocket 反向代理。主线程同时管理客户端、非阻塞后端连接和连接池；不创建工作线程、清理线程或隧道线程。正文流式转发，客户端持久连接与后端连接复用分别管理。

## 构建与运行

在仓库根目录执行：

```sh
make -C rps-server
cd rps-server
./rps start -c config/rps.conf
# 另一个终端
./rps stop
```

前台运行，支持 SIGINT/SIGTERM 停机。PID 文件仍为 `/tmp/rps.pid`，与教学最小版不能在同一 PID 命名空间同时启动。日志写入工作目录下的 `logs/access.log`。

默认路由 `device-manager:8000` 用于 Docker 网络。本地测试应使用独立配置，指向实际后端；不要修改或停止已有服务来释放端口。

默认 Docker Compose 直接构建本目录，无需覆盖配置：

```sh
# 仓库根目录
docker compose up --build
```

## 模块与状态

| 模块 | 职责 |
| --- | --- |
| `main.c` | 命令、信号、PID 与初始化/退出 |
| `reactor.c/.h` | epoll、连接所有权、非阻塞读写、背压、超时和关闭 |
| `protocol.c/.h` | 有界缓冲、HTTP 头解析/改写、增量 CL/chunked 消息边界 |
| `backend_pool.c/.h` | 单线程独占的后端池、失效检查及空闲回收 |
| `config.c/.h`、`common.h` | 配置、启动时 DNS、最长字符串前缀路由、公共定义 |
| `logger.c/.h` | 同步终端和文件日志 |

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
- 后端按 IPv4 地址和端口复用。只有完整、无剩余响应字节且允许持久连接的 HTTP 连接可回池。WebSocket 后端独占、不回池。
- 池满时建立临时后端连接，完成后关闭；池中正在使用的连接不会交给第二个请求。空闲池连接每轮非阻塞检查，60 秒回收；关闭或带未预期数据的连接失效。
- 复用前再次检查 socket；若对端恰好在检查后关闭，当前请求失败，不自动重放已经发送的请求，以免重复执行非幂等操作。

## 配置兼容

| 配置 | 当前含义 |
| --- | --- |
| `listen_ip`、`listen_port`、`routeN` | 原监听及最长字符串前缀路由规则，启动时解析 DNS |
| `worker_count` | 兼容解析但弃用，日志提示忽略；进程只有一个事件循环线程 |
| `backend_pool_size` | 可登记管理的后端连接数，含使用中和空闲连接 |
| `queue_capacity` | 活动客户端上限，包含 HTTP 与 WebSocket，不再表示工作队列 |
| `max_websocket_connections` | WebSocket 会话上限，超限返回 503 |
| `connect_timeout` | 非阻塞后端连接期限，超时返回 504 |

活动客户端达到上限时直接关闭新连接，避免为拒绝响应无限分配状态或阻塞循环；不保证这类拒绝返回 HTTP 503。这与原队列满时尝试发送 503 有区别。

HTTP 客户端读取/keep-alive 等待为 15 秒，普通后端读取为 10 秒，发送等待为 5 秒，WebSocket 握手后端读取为 15 秒。超时以实际读写进展及当前事件兴趣计算。WebSocket 隧道不因空闲计时关闭；持续有进展的 HTTP 不受 30 秒总时限约束。

## 验证与限制

```sh
# 仓库根目录；各套件串行运行
make -C rps-server test
RPS_TEST_TIMEOUTS=1 python3 rps-server/tests/test_epoll.py
RPS_TEST_TIMEOUTS=1 python3 rps-server/tests/test_compatibility.py
```

测试使用真实本地 TCP、临时配置和 mock 后端，包括后端复用、流式大正文、并发、背压、单线程/fd、WebSocket 与停机。超时扩展测试分别验证持续传输超过 30 秒、60 秒空闲池回收，需要额外等待。资源检查和原版对照方法见 [VALIDATION.md](VALIDATION.md)。

这里只保证网络 I/O 非阻塞：DNS 在启动阶段执行，配置、PID、终端与文件日志仍同步，慢磁盘或无人读取的 stdout 可拖慢循环。连接事件查找和超时扫描使用线性结构，连接池亦采用线性检查；不声称适用于无限连接数或所有负载下更高吞吐。

不新增 TLS、HTTP/2、CONNECT、动态 DNS/配置重载、通用 TCP 半关闭或完整 WebSocket 协议校验。`RPS_SERVER_REVIEW.md` 是阻塞版历史复盘，不代表当前实现。
