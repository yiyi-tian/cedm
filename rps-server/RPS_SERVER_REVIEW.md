# RPS 反向代理服务器代码复盘

> 历史文档：本文记录迁移前的阻塞线程版，不描述当前 epoll 实现。当前架构和验证见 [README.md](README.md) 与 [VALIDATION.md](VALIDATION.md)。
>
> 复盘对象：迁移前的 `rps-server`
> 代码版本：Git `aae6b97`（工作区原有 `logs/access.log` 行尾差异，本次未修改）
> 分析方式：静态代码审计，并用仓库内历史 `logs/access.log` 交叉核对部分执行路径；没有把历史日志当作当前环境的性能测试结果。

## 1. 结论先行

RPS 是一个用 C 和 POSIX socket/pthread 实现的 HTTP/1.x、WebSocket 反向代理。Docker 启动后，进程创建：

- 1 个主线程：监听 `0.0.0.0:8001`，执行阻塞式 `accept()`，把客户端连接放入任务队列；
- 20 个工作线程：从队列取出客户端连接，在同一线程中完成请求读取、解析、路由、后端连接、转发和客户端 keep-alive 循环；
- 1 个分离的连接池清理线程：每 30 秒扫描一次 HTTP 后端连接池，关闭空闲超过 60 秒的连接；
- 1 个全局 HTTP 后端连接池：最多记录 50 条连接；WebSocket 不使用该池，而是为每条隧道单独连接后端。

它的并发模型不是事件驱动，而是“固定工作线程 + 阻塞 I/O”。任务的粒度是**一个客户端 TCP 连接**，不是一条 HTTP 请求。因此，一个客户端 keep-alive 连接会持续占用一个工作线程；一条 WebSocket 则会在其整个存续期占用一个工作线程。配置中的 `worker_count = 20` 表示最多约 20 条同时被工作线程处理的客户端连接，并不等于 20 QPS，也不等于最多只能建立 20 条 TCP 连接——多出的已 `accept` 连接会进入无界队列等待。

代码主链路是：

```text
main
  -> rps_server_init
  -> accept 主循环
  -> queue_push(client_fd)
  -> worker_loop
  -> queue_pop
  -> handle_client
       -> recv_http_header
       -> detect_protocol
       -> HTTP: handle_http -> 后端连接池 -> forward_response
       -> WS:   handle_websocket -> 独立后端连接 -> tunnel_bidirectional
  -> rps_server_shutdown
```

## 2. 代码与模块边界

| 文件 | 主要职责 | 核心入口 |
|---|---|---|
| `main.c` | 命令行入口、信号、监听 socket、主 `accept` 循环、工作线程入口、停机编排 | `main`、`rps_server_init`、`worker_loop`、`rps_server_shutdown` |
| `thread_pool.c/.h` | 基于链表、互斥锁和条件变量的 FIFO 连接队列；线程句柄管理 | `queue_push`、`queue_pop`、`thread_pool_add_worker` |
| `protocol.c/.h` | HTTP 头/体解析、协议识别、代理头改写、HTTP 响应转发、WebSocket 隧道 | `handle_client`、`handle_http`、`handle_websocket`、`forward_response` |
| `backend_pool.c/.h` | HTTP 后端 TCP 连接的创建、复用、释放、空闲清理 | `get_backend_conn`、`release_backend_conn` |
| `config.c/.h` | 配置解析、最长前缀路由、PID 文件 | `parse_config_file`、`route_match` |
| `logger.c/.h` | 同时写 stdout 与 `logs/access.log` 的同步日志 | `log_write` |
| `common.h` | 常量与请求、响应、后端、连接池结构体 | `http_request_t`、`http_response_t`、`backend_conn_t` |
| `Dockerfile` / `Makefile` | 两阶段镜像构建，GCC `-O2 -pthread` 编译，容器启动命令 | `CMD ["./rps", "start", ...]` |

关键静态参数来自 `common.h:10-16` 和 `config/rps.conf:2-5`：

| 参数 | 值 | 语义 |
|---|---:|---|
| `listen_port` | 8001 | 对外代理端口 |
| `worker_count` | 20 | 固定工作线程数 |
| `listen()` backlog | 1024 | 内核已完成连接队列提示值，见 `main.c:91` |
| `KEEP_ALIVE_TIMEOUT` | 15 s | 客户端读超时；不是 WebSocket 隧道的整体生命周期 |
| `MAX_KEEP_ALIVE_REQUESTS` | 100 | 每条客户端连接最多处理的 HTTP 请求数 |
| `BACKEND_POOL_SIZE` | 50 | 被池管理的 HTTP 后端连接槽位数 |
| `BACKEND_IDLE_TIMEOUT` | 60 s | 池内空闲连接关闭阈值 |
| `MAX_HEADERS` | 64 | 请求/响应设计上的最大头字段数量 |
| `MAX_ROUTES` | 100 | 路由表上限 |

实际配置只有一条根路径路由：`/ -> device-manager:8000`。`route_match()` 会遍历全局路由表并选择最长匹配前缀（`config.c:121-145`），所以当前所有以 `/` 开头的路径都会进入 `device-manager:8000`。

## 3. 完整架构图

```mermaid
flowchart LR
    C[客户端<br/>HTTP 或 WebSocket]

    subgraph Docker[Docker Compose / backend bridge network]
        subgraph RPS[RPS 容器 :8001]
            M[主线程<br/>阻塞 accept 循环]
            Q[(FIFO 任务队列<br/>链表 / mutex / cond<br/>无容量上限)]
            W[20 个工作线程<br/>阻塞 I/O]
            HC[每连接 handle_client 循环]
            HP[HTTP 代理逻辑]
            WS[WebSocket 握手与隧道]
            BP[(HTTP 后端连接池<br/>50 槽位)]
            CT[清理线程<br/>每 30 秒扫描]
            RT[(只读路由表<br/>/ -> device-manager:8000)]
            LG[(stdout + access.log<br/>日志互斥锁)]
        end

        APP[device-manager<br/>Sanic :8000]
        MYSQL[(MySQL :3306)]
        REDIS[(Redis :6379)]
    end

    C -->|宿主机 8001:8001| M
    M -->|client_fd 入队| Q
    Q -->|client_fd 出队| W
    W --> HC
    HC -->|普通 HTTP| HP
    HC -->|Upgrade: websocket| WS
    HP --> RT
    WS --> RT
    HP <--> BP
    BP <-->|复用的 TCP 连接| APP
    WS <-->|独立 TCP 连接<br/>不进入连接池| APP
    CT -->|清理 idle slot| BP
    APP --> MYSQL
    APP --> REDIS
    M -.-> LG
    W -.-> LG
    HP -.-> LG
    WS -.-> LG
    BP -.-> LG
```

部署依据：

- `Dockerfile:4-17` 在 builder 镜像中执行 `make clean && make`；`Dockerfile:22-31` 只复制二进制和配置，并以 `./rps start -c /app/config/rps.conf` 启动。
- `docker-compose.yml:3-24` 将宿主机 `8001` 映射到 RPS，并把配置只读挂载、日志目录可写挂载。
- `docker-compose.yml:27-56` 中后端服务名是 `device-manager`，仅在 Compose 的 `backend` 网络暴露 `8000`。

## 4. 从进程启动开始的执行流程

### 4.1 命令分流

`main()` 位于 `main.c:149-210`，只接受两种形式：

```c
./rps start -c <config-path>
./rps stop
```

`stop` 分支读取 `/tmp/rps.pid`，再向其中的 PID 发送 `SIGINT`（`main.c:150-162`，`config.c:165-180`）。`start` 分支校验参数后，为 `SIGINT`、`SIGTERM` 安装同一个处理函数（`main.c:164-175`）。处理函数只把全局 `running` 置为 0（`main.c:28-32`）。

### 4.2 初始化顺序

`rps_server_init()` 的实际顺序如下：

```mermaid
sequenceDiagram
    participant Main as main 主线程
    participant Log as 日志模块
    participant Config as 配置/路由
    participant Net as 监听 socket
    participant Pool as 后端连接池
    participant Clean as 清理线程
    participant Workers as 工作线程池

    Main->>Log: log_init()
    Main->>Config: parse_config_file(path)
    Config-->>Main: 监听地址、worker_count、路由表
    Main->>Net: socket(AF_INET, SOCK_STREAM)
    Main->>Net: SO_REUSEADDR + bind + listen(1024)
    Main->>Pool: init_backend_pool()
    Pool->>Clean: pthread_create + detach
    Main->>Workers: thread_pool_create(20)
    Main->>Workers: queue_create()
    loop 20 次
        Main->>Workers: pthread_create(worker_loop, queue)
    end
    Main->>Config: create_pid_file()
    Main->>Net: 进入 accept 主循环
```

对应代码证据：

1. `log_init()` 创建/打开 `./logs/access.log`，设置为无缓冲（`logger.c:57-69`）。
2. `parse_config_file()` 先写入默认值，再逐行解析配置和路由；没有路由则初始化失败（`config.c:20-118`）。
3. 创建 IPv4 TCP socket，写入监听 IP/端口，启用 `SO_REUSEADDR`，依次 `bind()`、`listen(..., 1024)`（`main.c:65-96`）。
4. `init_backend_pool()` 清空 50 个槽位并启动一个 detached 清理线程（`backend_pool.c:61-86`）。
5. 创建线程池句柄数组与共享任务队列，然后启动配置数量的 `worker_loop()`（`main.c:100-111`）。
6. 初始化成功后创建 `/tmp/rps.pid`，进入主循环（`main.c:177-188`）。

历史日志也呈现了同样的顺序：`logs/access.log:1` 记录日志启动，`:8` 配置完成，`:9` 后端池完成，`:14` 线程池初始化，`:52` 开始监听。日志是一次历史运行样本，只用于印证控制流，不代表当前部署状态。

## 5. 主循环如何衔接工作线程循环

这是项目最重要的两级循环。

```mermaid
flowchart TD
    A[main: while running] --> B[阻塞 accept]
    B -->|成功| C[记录来源 IP/端口]
    C --> D[queue_push client_fd]
    D --> A
    B -->|EINTR 且 running=0| Z[退出主循环]
    B -->|EINTR 且仍运行| A
    B -->|其他错误| E[记录错误]
    E --> A

    Q[worker_loop: queue_pop] -->|队列为空且 running=1| WAIT[pthread_cond_wait]
    WAIT --> Q
    Q -->|得到 client_fd| H[handle_client]
    H --> Q
    Q -->|得到 -1 或停机且队列空| X[工作线程退出]
```

### 5.1 主 `accept` 循环

`main.c:188-207` 中，主线程每次只做三件事：

```c
while (running) {
    client_fd = accept(g_listen_fd, ...);
    if (client_fd >= 0) {
        queue_push(g_task_queue, client_fd);
    } else if (errno == EINTR && !running) {
        break;
    }
}
```

主线程不读取 HTTP，也不连接后端。这样可以让接入和业务代理解耦，但由于队列没有长度字段和容量限制，工作线程满载时，主线程仍会继续接收并为每个连接分配一个 `node_t`。

### 5.2 队列同步

`queue_push()` 在堆上创建节点，持有 `q->mutex` 修改链表尾部，然后 `pthread_cond_signal()` 唤醒一个等待线程（`thread_pool.c:42-62`）。

`queue_pop()` 在队列为空且 `running` 为真时执行 `pthread_cond_wait()`；有节点后从头部弹出，形成 FIFO（`thread_pool.c:64-85`）。条件变量等待会原子地释放互斥锁，因此生产者可以入队；被唤醒后会重新获得锁并再次检查条件。

### 5.3 工作线程循环

每个工作线程执行 `main.c:34-53`：

```c
while (1) {
    int client_fd = queue_pop(task_queue);
    if (client_fd == -1) break;
    if (client_fd > 0) handle_client(client_fd);
}
```

`handle_client()` 返回前会关闭客户端 fd，因此工作线程拿到的是连接的完整所有权。一个线程同一时刻只处理一条客户端连接，处理结束后才回到队列取下一条。

## 6. 工作线程内的客户端连接循环

`handle_client()` 位于 `protocol.c:909-960`。它先设置客户端 socket 的接收超时 15 秒、发送超时 5 秒，然后开始每连接循环：

```mermaid
flowchart TD
    S[handle_client client_fd] --> T[设置 RCVTIMEO=15s<br/>SNDTIMEO=5s]
    T --> R[recv_http_header<br/>读到 CRLF CRLF]
    R -->|超时/关闭/错误| CLOSE[close client_fd]
    R --> P[request_count++]
    P --> D{detect_protocol}
    D -->|HTTP| H[handle_http]
    H --> K{客户端 keep-alive<br/>且请求数小于 100?}
    K -->|是| R
    K -->|否| CLOSE
    D -->|WebSocket| W[handle_websocket]
    W --> CLOSE
    D -->|Unknown| B[发送 400]
    B --> CLOSE
```

`recv_http_header()` 以 4096 字节开始动态扩容，反复 `recv()`，直到发现 `\r\n\r\n`；一次读取超过头部末尾的数据作为 `extra_data` 返回（`protocol.c:132-188`）。这使常见的“请求头和一部分请求体同包到达”能够被处理。

`detect_protocol()` 验证请求行形态，并通过头部中同时出现 `Upgrade: websocket`、`Connection: Upgrade` 来区分 WebSocket，否则按 HTTP 处理（`protocol.c:204-250`）。

## 7. 普通 HTTP 代理主逻辑

### 7.1 完整时序

```mermaid
sequenceDiagram
    participant Client as 客户端
    participant Worker as 工作线程 / handle_client
    participant HTTP as handle_http
    participant Route as 路由表
    participant Pool as 后端连接池
    participant Backend as device-manager:8000

    Client->>Worker: HTTP 请求头 + 可选部分 body
    Worker->>Worker: recv_http_header + detect_protocol
    Worker->>HTTP: handle_http(header, extra_data)
    HTTP->>HTTP: parse_http_request
    HTTP->>HTTP: 判断客户端 keep-alive / Content-Length
    opt Content-Length > 0
        HTTP->>Client: 继续 recv 剩余请求体
    end
    HTTP->>Route: route_match(request.path)
    Route-->>HTTP: backend_t
    HTTP->>Pool: get_backend_conn
    alt 命中空闲池连接
        Pool-->>HTTP: 复用 fd，标记 in_use
    else 未命中
        Pool->>Backend: DNS + connect
        Pool-->>HTTP: 新 fd，尽量放入 50 槽池
    end
    HTTP->>HTTP: modify_headers + serialize
    HTTP->>Backend: 请求头
    opt 有 Content-Length body
        HTTP->>Backend: 请求体
    end
    Backend-->>HTTP: 响应头 + 可选部分 body
    HTTP->>HTTP: parse_http_response / 判断消息边界
    HTTP-->>Client: 响应头与响应体
    HTTP->>Pool: release_backend_conn(是否可复用)
    HTTP-->>Worker: 返回客户端 keep-alive 决策
```

### 7.2 请求解析和请求体

`parse_http_request()` 解析请求行到 `method/path/version`，再按冒号拆分最多 64 个头字段（`protocol.c:252-308`）。

`handle_http()` 用原始请求的 `Connection` 和 HTTP 版本决定客户端连接是否继续，用 `Content-Length` 决定是否读取请求体（`protocol.c:699-721`）。`recv_http_body()` 会先消费 `extra_data` 中已到达的字节，再阻塞读取余量（`protocol.c:310-338`）。

### 7.3 路由与后端连接

路径通过 `route_match()` 做最长前缀匹配。随后 `get_backend_conn()`：

1. 锁住全局连接池，查找后端 IP、端口相同且 `in_use == 0` 的槽位；
2. 用 `SO_ERROR` 做一次有限的状态检查，成功则标记 `in_use = 1` 并复用；
3. 没有可用项时，在锁外执行阻塞式 DNS 解析和 `connect()`；
4. 重新加锁，处理“其他线程刚好已经建好空闲连接”的竞争；
5. 有空槽则把新连接纳入池；池满则把 fd 作为未管理连接返回，释放时直接关闭。

代码位置是 `backend_pool.c:123-270`。这里的“50”是缓存槽位上限，不是硬连接上限，也没有等待池中连接的机制。

连接池状态机可概括为：

```mermaid
stateDiagram-v2
    [*] --> Invalid
    Invalid --> InUse: connect 成功并占用空槽
    Idle --> InUse: get_backend_conn 复用
    InUse --> Idle: 响应允许 keep-alive
    InUse --> Invalid: 响应不可复用或转发失败 / close
    Idle --> Invalid: 空闲超过 60 秒
    Invalid --> [*]: shutdown
```

### 7.4 代理请求头改写

`modify_headers()`（`protocol.c:516-584`）执行：

- 追加/写入 `X-Forwarded-For`；
- 写入 `X-Real-IP`；
- 把原 `Host` 保存为 `X-Forwarded-Host`；
- 将 `Host` 改成后端的 `ip:port`；
- 固定写入 `X-Forwarded-Proto: http`；
- 根据客户端 keep-alive 重建 `Connection`；
- 删除 `Proxy-Connection`、`Keep-Alive`、`TE`、`Trailer`、`Transfer-Encoding`、`Upgrade`。

之后 `serialize_http_request()` 重建请求头文本，`send_all()` 先发头，再发 `Content-Length` 指定的 body（`protocol.c:470-497`、`:735-760`）。路径本身不重写，仍把原始 `request->path` 发给后端。

### 7.5 后端响应转发

`forward_response()`（`protocol.c:586-697`）先读完整响应头，然后试图根据三类消息边界转发响应体：

- `Transfer-Encoding: chunked`：逐 chunk 转发，直到 0 长度块和 trailer 结束；
- `Content-Length > 0`：精确转发指定字节数；
- `Connection: close` 且无上述长度：一直读到后端关闭；
- 其余情况：只发送读取响应头时已经顺带读到的 `extra_data`。

最终返回“后端连接是否可继续复用”，由 `release_backend_conn()` 把连接置回 idle 或关闭。`handle_http()` 自身返回的却是**客户端请求**的 keep-alive 决策，供 `handle_client()` 决定是否继续读取下一条请求。二者是两个不同层次的连接生命周期。

## 8. WebSocket 代理主逻辑

WebSocket 入口是 `handle_websocket()`（`protocol.c:773-859`）。

```mermaid
sequenceDiagram
    participant Client as WebSocket 客户端
    participant Worker as 工作线程
    participant Backend as device-manager:8000

    Client->>Worker: HTTP Upgrade 请求
    Worker->>Worker: detect_protocol = WebSocket
    Worker->>Backend: connect_backend（不使用连接池）
    Worker->>Worker: 改写代理头并恢复 Upgrade 头
    Worker->>Backend: 转发 Upgrade 请求
    Backend-->>Worker: HTTP 101 Switching Protocols
    Worker-->>Client: 转发 101 及同批额外数据
    loop 隧道存续期
        Worker->>Worker: select(client_fd, backend_fd, 无超时)
        Client->>Worker: WebSocket 原始字节
        Worker->>Backend: send_all 原样转发
        Backend-->>Worker: WebSocket 原始字节
        Worker-->>Client: send_all 原样转发
    end
    Worker->>Backend: close
    Worker->>Client: handle_client 最终 close
```

这里没有解析 WebSocket frame。代理只验证后端返回状态码 101，之后通过 `select()` 等待任一 fd 可读，用 8192 字节缓冲区双向复制原始字节（`protocol.c:861-907`）。任一端 `recv <= 0` 或发送失败，整条隧道结束。

历史日志 `logs/access.log:251-265` 展示了真实的检测、路由、101 升级和隧道建立路径，说明这条主链在历史运行中被执行过。

## 9. 后台连接池清理循环

`pool_cleanup_thread()`（`backend_pool.c:47-59`）是独立于 20 个工作线程的第 21 个辅助线程：

```c
while (running) {
    sleep(30);
    cleanup_idle_connections();
}
```

`cleanup_idle_connections()` 在连接池锁内扫描全部 50 个槽位，仅处理 `is_valid && !in_use` 的连接；当 `now - last_used > 60` 时关闭并清空槽位（`backend_pool.c:89-121`）。工作线程持有的连接不会被清理线程关闭。

## 10. 停机流程

正常设计路径如下：

```mermaid
flowchart TD
    S[SIGINT / SIGTERM] --> R[running = 0]
    R --> A[accept 因 EINTR 返回]
    A --> M[主循环退出]
    M --> L[关闭 listen fd]
    L --> P[向队列推入 worker_count 个 -1]
    P --> J[逐个 pthread_join 工作线程]
    J --> Q[销毁任务队列]
    Q --> B[关闭后端连接池]
    B --> PID[删除 /tmp/rps.pid]
    PID --> LOG[关闭日志]
```

对应 `main.c:118-147`、`:199-209`。空闲工作线程从队列拿到 `-1` 后退出；正在处理客户端的线程要等 `handle_client()` 返回，线程池销毁才能完成。

需要注意，代码中的 WebSocket 隧道 `select(..., NULL)` 没有超时，也不检查 `running`。因此活跃或静默但未断开的 WebSocket 可以阻止工作线程返回，`pthread_join()` 就可能永久等待。历史日志给出了与此一致的样本：`:265` 建立隧道，`:266` 收到 SIGTERM，之后只记录了 19 条工作线程退出，没有隧道关闭、`Server shutdown complete` 或日志停止记录。这个样本与代码相互支持，但仍不替代专门的停机测试。

## 11. 关键设计认识

### 11.1 三个循环不是同一个循环

1. **主线程循环**：只接收连接并入队，见 `main.c:188-207`。
2. **工作线程循环**：不断从队列拿一条客户端连接，完整处理后再取下一条，见 `main.c:40-49`。
3. **客户端连接循环**：在同一客户端 TCP 连接上处理最多 100 条顺序 HTTP 请求，见 `protocol.c:913-956`。WebSocket 升级后不再回到 HTTP 请求循环。

此外还有一个连接池清理循环和每条 WebSocket 独占的隧道循环。

### 11.2 HTTP 与 WebSocket 的后端连接策略不同

- HTTP：优先复用全局连接池；响应转发完成后按后端响应语义释放或关闭。
- WebSocket：调用 `connect_backend()` 直接建连，整个隧道独占，结束后直接关闭，绝不回池。

这是正确的职责分离：升级后的 WebSocket 已不再是一条可供其他 HTTP 请求复用的普通空闲连接。

### 11.3 线程容量受“长连接”而非单纯请求量支配

由于所有 I/O 都在工作线程中阻塞：

- 慢客户端、慢后端、客户端 keep-alive 等待都会占用线程；
- 每条 WebSocket 在整个生命周期占用一个线程；
- 若 20 条 WebSocket 同时长期存在，新的 HTTP 连接仍可能被主线程接收，但只能在任务队列等待。

这属于由并发模型直接推出的**高概率容量风险**。它是否已经成为现网瓶颈、在何种并发下发生，仍需要混合 HTTP/WebSocket 压测才能量化，不能从静态代码直接声称当前 QPS 或 P95/P99。

## 12. 代码审计发现

本节用于学期复盘中的“实现得失”。“确定缺陷”表示代码本身足以证明；“容量风险”仍需运行测试确定影响规模。

### 12.1 已确认的正确性缺陷

#### A. 响应结构体被当作请求结构体使用，产生越界访问和未定义行为

`common.h:23-39` 中两个结构体的布局完全不同：

```c
typedef struct {
    char method[16];
    char path[2048];
    char version[16];
    header_entry_t headers[MAX_HEADERS];
    int header_count;
    char* body;
} http_request_t;

typedef struct {
    char version[16];
    int status_code;
    char status_text[64];
    header_entry_t headers[MAX_HEADERS];
    int header_count;
    char* body;
} http_response_t;
```

但 `parse_http_response()` 在 `protocol.c:402` 调用：

```c
add_header((http_request_t*)resp, key, value);
```

`forward_response()` 又在 `protocol.c:606-618` 用同样的强转调用 `get_header()`。这不是合法的公共前缀复用：`http_request_t.headers` 位于 2048 字节 `path` 之后，而 `http_response_t.headers` 位于状态字段之后；`header_count` 的偏移也完全不同。于是辅助函数会在错误位置写响应头，并在 `http_response_t` 对象边界之外访问“请求的 header_count”。

历史日志曾打印出正确的 `cl=49`，只能说明该未定义行为在那次内存布局下“碰巧工作”，不能证明实现正确。它会直接影响响应体边界、后端 keep-alive 判断和后续连接复用，是本项目最优先的正确性问题。

#### B. WebSocket 用 `strlen()` 读取未保证 NUL 结尾的头缓冲区

`recv_http_header()` 返回的 `buffer` 只按收到的字节写入，没有在 `total` 或 `header_len` 后写 `\0`（`protocol.c:132-188`）。但 `handle_websocket()` 使用 `strlen(header_buffer)`（`:773-775`）。这会越过有效数据寻找偶然的 NUL 字节，属于未定义行为。调用方已经持有准确的 `header_len`，却没有传入该函数。

#### C. 请求头大小无上限，单行复制又没有长度校验

`recv_http_header()` 会持续倍增缓冲区，直到读到头结束，没有最大头大小。之后 `parse_http_request()` / `parse_http_response()` 把 `line_len` 字节复制到固定的 `char line[4096]`，没有先验证 `line_len < sizeof(line)`（`protocol.c:270-292`、`:374-392`）。超长请求行或头字段行可造成栈缓冲区越界；持续不结束的头部还会造成内存持续增长。

#### D. chunked 请求体不受支持，却删除了其分帧头

请求体只按 `Content-Length` 读取（`protocol.c:708-719`）。`modify_headers()` 又无条件删除 `Transfer-Encoding`（`:569-574`）。因此 `Transfer-Encoding: chunked` 请求不会被按 chunk 读取，后端也收不到原分帧信息，消息语义被破坏。

#### E. HTTP pipelining 中已提前读取的下一条请求会被丢弃

`recv_http_header()` 可能一次读到“当前请求体 + 下一条请求”的字节。`recv_http_body()` 最多只复制当前 `Content-Length`，剩余字节随后随 `extra_data` 一起被释放（`protocol.c:310-325`、`:721`）。无 body 时，所有 `extra_data` 直接被释放。项目支持顺序 keep-alive，但不正确支持 HTTP/1.1 pipelining。

#### F. chunked 响应没有把 `extra_data` 纳入 chunk 解析状态

如果后端一次 `recv()` 同时返回响应头和部分 chunk，`forward_response()` 先把 `extra_data` 原样发给客户端，再调用 `read_chunked_body()` 从 socket 中重新期待 chunk-size 行（`protocol.c:633-642`）。解析器不知道已提前收到的 chunk 字节，可能从 chunk 中部开始解析，导致失败或等待错误的数据边界。

#### G. 定长响应中途失败仍可能把后端连接放回池中

在 `Content-Length` 分支，后端 `recv <= 0` 或向客户端发送失败只会 `break`（`protocol.c:655-667`），`ret` 仍为 0，函数最后可能返回 `backend_keep_alive = 1`。调用方随即把连接标为可复用（`:762-763`）。这会把响应未读完或状态不明的连接放回池，污染下一次请求。

#### H. 400 响应的 Content-Length 与正文不一致

`send_400()` 声明 `Content-Length: 12`，正文 `Bad Request` 实际为 11 字节（`protocol.c:499-502`）。由于同时声明 `Connection: close`，多数客户端最终会以 EOF 结束，但长度字段仍然错误。

### 12.2 高概率可靠性/容量风险

| 风险 | 代码依据 | 可能表现 | 如何验证 |
|---|---|---|---|
| 长 WebSocket 占满工作线程 | `worker_loop -> handle_client -> tunnel_bidirectional` 全程同步；`select` 无总超时 | HTTP 连接在队列等待，延迟陡增 | 逐步增加 WS 长连接，同时持续 HTTP 负载，观察队列长度、P95/P99；当前代码需先补观测字段 |
| 停机被 WebSocket 卡住 | 隧道不检查 `running`，停机先 `pthread_join` | SIGTERM 后容器迟迟不能退出 | 保持 1 条和 20 条 WS，发送 SIGTERM，测退出时间并核对日志 |
| 无界任务队列 | `queue_t` 无 size/capacity；每次 accept 都 malloc | 过载时内存上涨，排队超时不可控 | 慢后端 + 连接洪峰，采集 RSS、已 accept 数、处理数 |
| 阻塞 DNS/connect | `getaddrinfo()`、`connect()` 没有显式连接超时 | 后端异常时工作线程长时间被占 | 注入不可达后端，测每线程阻塞时长与失败恢复 |
| 后端复用存活检查不足 | 仅检查 `SO_ERROR` | 复用已被对端关闭的连接，首发失败 | 让后端主动回收 keep-alive，再触发池复用 |
| 日志成为串行热点 | 每条日志 stdout `fflush`；文件无缓冲且持全局 mutex 再 `fflush`（`logger.c:65,79-104`） | 高负载下 I/O 与锁竞争占比上升 | 相同负载下比较详细日志与采样/缓冲日志，但需先设计可回滚开关 |
| 发送超时后忙循环 | `send_all()` 对 `EAGAIN` 立即 continue（`protocol.c:340-353`） | 慢接收端下线程高 CPU 或迟迟不退出 | 限速/暂停客户端读取，观察 CPU 和线程栈 |
| 信号处理可能死锁或行为未定义 | `signal_handler()` 中调用包含锁、stdio、时间函数的 `LOG_INFO` | 信号恰好打断日志临界区时卡住 | 代码层先改为只写标志/自管道；现状可做重复停机压力测试 |

### 12.3 其他边界问题

- `queue_push()` 分配失败时没有关闭传入 fd，也没有把失败返回给主循环（`thread_pool.c:42-47`），会泄漏客户端连接。
- `thread_pool_add_worker()` 不检查 `pthread_create()` 返回值却总是增加 `pool->count`（`thread_pool.c:119-128`），后续可能 `join` 无效线程句柄。
- `route_match()` 未匹配时返回全零 `backend_t`，调用方仍尝试连接（`config.c:121-145`、`protocol.c:723-725`）；当前根路由掩盖了这个分支。
- 协议检测要求文本中出现连续的 `Connection: Upgrade`，没有解析逗号分隔 token；合法的 `Connection: keep-alive, Upgrade` 可能不被识别为 WebSocket（`protocol.c:241`）。
- HTTP 响应头原样发给客户端，而客户端连接是否继续由原请求单独决定；例如后端返回 `Connection: close` 时，客户端仍可能被留在读取循环直到下一次读到 EOF/超时。
- PID 文件没有文件锁或进程身份校验；陈旧 PID 有向无关进程发送 SIGINT 的可能（`config.c:147-180`）。
- 清理线程是 detached，停机不等待它退出；它最多还会睡眠 30 秒，并可能与日志关闭阶段交错（`backend_pool.c:47-82`）。

## 13. 日志能证明什么、不能证明什么

仓库中的 `logs/access.log` 可以支持以下历史事实：

- 该二进制曾按配置创建 20 个工作线程并监听 8001；
- `/devices` 的 HTTP 请求曾完成路由、后端连接、响应解析和池释放；
- `/ws/connect` 曾成功得到后端 101 并建立双向隧道；
- 空闲后端连接曾被清理线程关闭；
- 至少一次 SIGTERM 发生在 WebSocket 存续期间，日志没有走到完整停机尾声。

它不能证明：当前环境仍在运行、当前吞吐量、CPU/内存容量、P50/P95/P99、错误率，或上述容量风险已经在现网触发。日志本身也没有请求耗时、队列深度和活跃工作线程等关键指标。

## 14. 建议的讲解顺序

课堂或答辩时可以按以下主线讲述：

1. **一句话定位**：RPS 是部署在客户端与 device-manager 之间的 C 语言 L7 反向代理，同时支持 HTTP/1.x 和 WebSocket。
2. **启动阶段**：配置和路由 → 监听 socket → 后端连接池/清理线程 → 20 个工作线程 → PID 文件 → accept。
3. **并发模型**：主线程只接入；FIFO 队列衔接；工作线程以“客户端 TCP 连接”为工作单位。
4. **HTTP 路径**：解析 → 最长前缀路由 → 池化后端连接 → 代理头改写 → 按响应消息边界转发 → 双侧 keep-alive 生命周期。
5. **WebSocket 路径**：HTTP Upgrade → 独立后端连接 → 校验 101 → `select` 双向字节隧道。
6. **资源回收**：HTTP 池空闲清理、客户端关闭、信号停机与线程 join。
7. **复盘得失**：结构清晰、模块边界直观、连接复用思路合理；但自制 HTTP 解析与阻塞线程模型带来了响应结构体未定义行为、消息分帧边界、长连接容量和优雅停机问题。

## 15. 后续验证建议

如果后续课程要求从“代码复盘”进入“修复与优化”，建议严格分阶段：

1. 先为队列长度、活跃/空闲 worker、HTTP/WS 活跃连接、请求耗时、后端池状态增加低开销观测；
2. 先修正确性：拆分请求/响应头操作函数或引入公共 header 容器，修复长度边界、buffer 传递和失败连接回收；
3. 做协议回归：GET/POST、零长度/大 body、chunked、HTTP/1.0/1.1 keep-alive、后端主动关闭、WS 握手与双向消息；
4. 做混合负载：不同数量长 WebSocket + 持续 HTTP，并记录 QPS、P50/P95/P99、错误率、队列深度、CPU/RSS；
5. 做停机测试：空闲、HTTP 正在处理、WebSocket 存续三种状态下发送 SIGTERM，设定明确的退出时间上限；
6. 保留修复前后独立数据。没有压测数据前，不给出虚构的容量数字，也不把线程模型风险直接写成已确认的现网根因。

## 16. 关键调用索引

```text
Docker CMD
└─ main                                           main.c:149
   ├─ stop -> read_pid_file -> kill(SIGINT)       main.c:150-162
   └─ start
      ├─ sigaction                                main.c:170-175
      ├─ rps_server_init                          main.c:55-116
      │  ├─ log_init                              logger.c:57
      │  ├─ parse_config_file                     config.c:20
      │  ├─ socket/bind/listen                    main.c:65-96
      │  ├─ init_backend_pool                     backend_pool.c:61
      │  │  └─ pool_cleanup_thread                backend_pool.c:47
      │  ├─ thread_pool_create + queue_create     thread_pool.c:10,87
      │  └─ thread_pool_add_worker(worker_loop)   thread_pool.c:119
      ├─ create_pid_file                          config.c:147
      ├─ accept loop                              main.c:188-207
      │  └─ queue_push                            thread_pool.c:42
      └─ rps_server_shutdown                      main.c:118-147

worker_loop                                      main.c:34
└─ queue_pop                                     thread_pool.c:64
   └─ handle_client                              protocol.c:909
      ├─ recv_http_header                        protocol.c:132
      ├─ detect_protocol                         protocol.c:204
      ├─ handle_http                             protocol.c:699
      │  ├─ parse_http_request                   protocol.c:252
      │  ├─ recv_http_body                       protocol.c:310
      │  ├─ route_match                          config.c:121
      │  ├─ get_backend_conn                     backend_pool.c:165
      │  │  └─ connect_backend                   backend_pool.c:123
      │  ├─ modify_headers                       protocol.c:516
      │  ├─ serialize_http_request + send_all    protocol.c:470,340
      │  ├─ forward_response                     protocol.c:586
      │  └─ release_backend_conn                 backend_pool.c:272
      └─ handle_websocket                        protocol.c:773
         ├─ connect_backend                      backend_pool.c:123
         ├─ 转发 Upgrade / 校验 101
         └─ tunnel_bidirectional                 protocol.c:861
```

---

本复盘的核心判断均来自上述文件和行号。涉及容量、性能和现网影响的部分明确保留为待验证项；涉及结构体布局、缓冲区边界和控制流的部分则属于静态代码可以直接确认的事实。

## 17. 修复后复核（2026-09-08）

本节保留前文作为修复前快照；行号和旧调用图不再代表当前源码。修复后的实现仍采用 pthread 与阻塞 socket，没有使用 `select`、`poll` 或 `epoll`。

### 17.1 已完成修复

| 原问题 | 当前处理 |
|---|---|
| 响应结构体被强转为请求结构体 | 响应头使用独立的类型安全读写逻辑，不再进行结构体强转 |
| WebSocket 对非 NUL 头部调用 `strlen` | 请求只使用缓冲读取器返回的准确长度 |
| 请求头无限增长、固定行缓冲越界 | 头部限制为 32 KiB、单行 4096 字节、字段 64 个；超限请求返回 431 |
| chunked 请求被破坏 | 支持分片读取、chunk extension 和 trailer 的流式原样转发 |
| HTTP pipelining 丢弃下一请求 | 每条客户端连接保留超前读取字节，按顺序处理流水线请求 |
| chunked 响应忽略 `extra_data` | 请求与响应统一从保留缓冲区消费，chunk 状态从头部后的首字节继续 |
| 定长响应失败仍回池 | 只有完整、边界明确且无残留字节的响应连接才允许回池 |
| 400 Content-Length 错误 | 错误响应统一按实际正文长度生成并完整发送 |
| 长 WebSocket 占满 worker | 101 后移交给两个专用阻塞转发线程，worker 立即回到任务队列 |
| WebSocket 与停机互相阻塞 | 活动 socket/隧道可被 `shutdown()` 唤醒；停机等待所有会话归零 |
| 无界任务队列 | 队列有容量、入队可失败；过载返回 503，销毁时关闭待处理 fd |
| 信号处理函数调用日志 | handler 只写 `sig_atomic_t`，日志和资源回收在主线程执行 |
| 线程创建返回值未检查 | worker 和 WebSocket 线程创建均检查结果并回滚资源 |
| 无路由仍连接全零地址 | 无匹配路由直接返回 404 |
| WebSocket Upgrade 同包首帧丢失 | 头部后的客户端字节在隧道移交前按序转发后端 |
| 清理线程 detached 且固定 sleep | 改为条件变量定时等待，停机主动唤醒并 join |
| 陈旧 PID 和重复实例 | PID 文件持有独占生命周期锁，stop 前验证 PID 是否存活 |

### 17.2 新容量基线与验证

- 默认 `worker_count=128`、`backend_pool_size=256`、`queue_capacity=2048`、`max_websocket_connections=256`、`connect_timeout=5`；旧配置缺字段时使用这些默认值。
- WebSocket 会话方向线程使用 256 KiB 栈，并受会话上限约束；达到上限返回 503。
- 自动化测试覆盖阻塞双向隧道、标准 Upgrade、Upgrade 同包首帧、SIGTERM、chunked 请求/响应、trailer、pipelining 和 431。
- `make test` 同时检查最终二进制不引用 I/O 复用符号。

### 17.3 仍需运行数据确认

- 128 个 worker、256 个 WebSocket 会话和 256 个后端缓存槽是课程环境的高并发默认值，不是性能结论；仍需混合压测记录 QPS、P95/P99、RSS、线程数和拒绝率。
- 后端池容量是可缓存连接槽数量；池满时新连接仍作为非池化连接使用，因此不是后端总连接硬上限。
- 同步日志仍可能在极高吞吐下形成锁竞争；高频逐次接收日志已从主链移除，但是否需要异步日志应由压测决定。
