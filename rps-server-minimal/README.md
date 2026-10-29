# RPS 最小纯多线程版

这是课程用的基线实现，用来直接展示“一条客户端连接对应一个线程”的阻塞 I/O 模型。主版本位于 `../rps-server`，采用可配置单/多线程 epoll；默认 Docker Compose 使用主版本。

## 目录结构

```text
rps-server-minimal/
├── src/          # 程序入口、配置解析与阻塞代理实现
├── include/      # 公共定义与模块接口
├── config/       # 运行配置示例
├── tests/        # HTTP/WebSocket 集成测试
├── build/        # 程序、对象文件及依赖文件，Git 忽略
├── Makefile      # 构建、测试与清理入口
└── README.md
```

`make` 或 `make rps` 生成 `build/rps`，`.o` 和 `.d` 文件也保存在 `build/`。`make clean` 清理构建目录及旧版遗留在模块根目录的产物。`make sanitize-test` 使用 AddressSanitizer/UndefinedBehaviorSanitizer 构建并运行测试；切回普通构建前执行 `make clean`。

## 并发模型

```text
main thread: accept
  └── detached client thread
        ├── HTTP: client <-> backend（只处理一个请求）
        └── WebSocket
              ├── client thread: client -> backend
              └── relay thread:  backend -> client
```

程序只调用阻塞式 `accept`、`connect`、`recv` 和 `send`。它没有线程池、任务队列、后端连接池，也没有 `select`、`poll` 或 `epoll`。

## 构建和运行

以下命令在 `rps-server-minimal/` 目录执行，需要 Linux、GCC、GNU Make；测试另需 Python 3。运行前确认没有其他实例使用 `/tmp/rps.pid`。

```bash
make
./build/rps start -c config/rps.conf
./build/rps stop
make test
```

配置保留监听地址、监听端口和最长前缀路由：

```ini
listen_ip = 0.0.0.0
listen_port = 8001
route1 = / device-manager 8000
```

如果传入增强版配置，`worker_count`、`backend_pool_size` 等未知字段会被忽略。

## 明确限制

- 每条 HTTP 客户端连接只代理一个请求，完成后关闭，不支持 keep-alive 和 pipelining。
- 请求正文只支持唯一且合法的 `Content-Length`；拒绝 chunked 和 `Expect`。
- 每次请求都重新连接后端；响应通过 `Connection: close` 确定结束。
- WebSocket 只检查 101 握手并原样搬运字节，不解析 frame。
- 线程数量不设上限，也不等待 detached 客户端线程优雅退出。
- 不提供 TLS、限流、缓存、异步日志或生产级慢连接防护。

这些限制是刻意保留的：该目录用于解释最小纯多线程模型，而不是替代增强版。
