# 单线程 epoll 迁移验证（历史记录）

本文记录基线提交 `e2a0c21`，其中的复现命令对应该提交中的脚本。当前多线程版本验证见 [VALIDATION.md](VALIDATION.md)。

验证日期：2026-10-25。环境：本机 Linux、GCC 13.3.0、Python 3.12.3、Valgrind 3.22.0、Docker 29.9.2。镜像采用仓库原有 Debian bookworm 两阶段构建。

## 基线与验收

基线来自本次改造前的 `rps-server` 工作区，先复制到隔离目录再编译。原 C 隧道测试、HTTP 后端复用/流水请求、WebSocket 集成及禁止 I/O 多路复用符号检查全部通过。教学最小版没有代码改动。

| 项目 | 结果 |
| --- | --- |
| C11 构建 | `-Wall -Wextra -Wpedantic`，无编译警告 |
| 原 HTTP 回归 | chunked 扩展/trailers、流水请求、同一后端 TCP 复用及 431 通过 |
| WebSocket | 101、握手附带字节、双向 1 MiB 二进制、背压、后端尾部数据、SIGINT/SIGTERM 通过 |
| 大正文与流式上传 | 普通及 chunked 上传超过 2 MiB，后端在上传结束前收到数据；10 MiB 响应慢读后内容完整 |
| 协议边界 | 二进制 CL、分片、HEAD/204/304、EOF、103、Expect/100、HTTP/1.0/1.1 与 100 次限制通过 |
| 后端池 | 跨客户端复用、使用中不共享、池满临时连接、脏数据失效、对端关闭失效、60 秒空闲回收通过 |
| 并发与背压 | 慢后端/上传/下载期间独立请求完成；40 并发客户端发起 120 请求正确；中间响应洪泛和大最终头下无持续空转 |
| 异常与超时 | 重复 CL、TE+CL、非法 chunk、拒绝连接 502、连接超时 504、截断响应、客户端断连及部分请求清理通过 |
| 长时间行为 | 客户端半请求空闲 15 秒关闭；持续响应 32 秒完整结束；WebSocket 空闲 16 秒仍可通信 |
| 容量 | WebSocket 上限返回 503；活动客户端上限拒绝溢出，释放后可继续服务 |
| 线程与 fd | 运行时 `/proc/<pid>/task` 为 1；无池场景 fd 恢复基线，保留空闲池场景 fd 稳定；停机释放连接并移除 PID |
| Valgrind | HTTP/异常/背压、WebSocket、连接池/流式三套件均 0 errors、退出 0 bytes；仅剩标准流和继承的 Valgrind 日志 fd |
| 系统调用 | strace 确认 NONBLOCK 监听/accept/后端、epoll_wait、EINPROGRESS → EPOLLOUT → SO_ERROR；符号检查无 pthread_create/select/poll |
| 部署配置 | Docker 镜像构建与默认 Compose 配置解析通过；未启动完整 MySQL/Redis/业务服务栈 |

原阻塞隧道 C 单测依赖已删除的线程函数，现由真实 TCP WebSocket 测试覆盖。原禁止 epoll 的检查改为要求 epoll 且禁止创建线程。HTTP 回归没有放宽后端复用断言。

## 本机对照测量

使用 `tests/benchmark.py`，原版和新版依次运行，相同 Python HTTP 后端、配置和日志方式。每版预热 10 次，测量 400 次请求、并发 16、正文 1024 字节；慢连接场景保持 128 条未完成请求头，在 1.5 秒后释放并观察独立请求。

| 指标 | 原阻塞线程版 | 单线程 epoll |
| --- | ---: | ---: |
| 线程数 | 130 | 1 |
| 短请求阶段 RSS（KiB） | 21,792 | 2,164 |
| 128 慢连接时 RSS（KiB） | 21,792 | 8,136 |
| 短请求完成速率（请求/秒） | 57.3 | 71.7 |
| 短请求延迟 p50（毫秒） | 233.48 | 183.96 |
| 短请求延迟 p95（毫秒） | 523.23 | 409.57 |
| 128 慢连接时独立请求（毫秒） | 1,519.84 | 21.22 |

这是共享开发环境中的一次对照，不是生产容量指标。Python 后端、同步日志、操作系统调度和同时运行的构建任务都会影响吞吐及延迟；首轮与末轮测量也有波动。慢连接场景刻意占满原版 128 个工作线程，用于验证单线程事件循环不因这些连接等待而阻塞独立请求。不能据此声称所有负载下都会得到相同提升。

## 复现命令

从仓库根目录执行，测试必须串行，不能与已有 `/tmp/rps.pid` 实例同时运行：

```sh
make -C rps-server test
RPS_TEST_TIMEOUTS=1 python3 rps-server/tests/test_epoll.py
RPS_TEST_TIMEOUTS=1 python3 rps-server/tests/test_compatibility.py

RPS_RUNNER='valgrind --leak-check=full --show-leak-kinds=all --track-fds=yes --error-exitcode=99 --log-file=/tmp/rps-valgrind-http.log' python3 rps-server/tests/test_epoll.py
RPS_RUNNER='valgrind --leak-check=full --show-leak-kinds=all --track-fds=yes --error-exitcode=99 --log-file=/tmp/rps-valgrind-ws.log' python3 rps-server/tests/test_websocket_flow.py
RPS_RUNNER='valgrind --leak-check=full --show-leak-kinds=all --track-fds=yes --error-exitcode=99 --log-file=/tmp/rps-valgrind-pool.log' python3 rps-server/tests/test_compatibility.py
RPS_RUNNER='strace -o /tmp/rps-strace.log -e trace=network,epoll_wait,epoll_ctl,close' python3 rps-server/tests/test_curl_smoke.py

# baseline/rps 须由迁移前源码在隔离目录构建，不能用当前二进制代替。
python3 rps-server/tests/benchmark.py --baseline /path/to/baseline/rps

docker build -t cedm-rps:epoll-validation rps-server
docker compose config --quiet
```

本机初次 Docker 构建遇到构建容器 DNS 失败，实际通过的命令使用 `--network=host --build-arg HTTP_PROXY --build-arg HTTPS_PROXY`，读取已有环境代理变量；未修改 Dockerfile、系统 DNS 或部署环境。

本次原始验证日志位于 `/tmp/rps-epoll-validation/`，原版快照位于 `/tmp/rps-baseline.0JSWNI/rps-server/`，两者均为本机临时产物，不是仓库交付依赖。

## 保留的限制

DNS、PID/配置文件和日志仍同步；事件和连接池扫描为线性结构。WebSocket 是透明隧道，不提供帧校验或通用 TCP 半关闭。未强行注入所有系统调用的 EINTR、立即完成 connect 或分配失败分支；这些路径有代码处理，但不宣称全部动态覆盖。行为及配置变化详见 [README.md](README.md)。
