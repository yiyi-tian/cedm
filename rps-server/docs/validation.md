# 多线程 epoll 验证

基线提交：`e2a0c21ecc9b74bb4030387149c7f9a7443fe26e`（目录上移及单线程 epoll 完整版本）。多线程改造在 `refactor/rps-multi-reactor` 分支完成；本文记录本地验证结果，不代表已部署或发布。历史验证可通过 Git 查阅；当前报告保留对照所需的基线提交、复现命令及原始测量数据。

## 功能与资源

2026-10-25，本机 Linux/GCC 13.3、Python 3.12、Valgrind 3.22 验证：

| 检查 | 结果 |
| --- | --- |
| 完整协议回归 | `reactor_threads=1、2、4` 均通过 HTTP、chunked/大正文、WebSocket、keep-alive/流水请求、超时、背压和停机测试 |
| 线程数及所有权 | 模式 1 实际 1 线程；模式 2/4 实际 3/5 线程。各工作线程均接管连接，同一连接的多次请求始终由同一个 worker 处理 |
| 全局限额 | 客户端容量 32 不随工作线程数倍增；并发 8 次 WebSocket 握手仅允许 2 个会话；4 个 worker 共用登记后端额度 1，只有一个连接能留池，其余为临时连接 |
| 后端复用 | 单线程保留跨客户端复用；多线程验证每个 worker 内复用及不同 worker 之间 socket 隔离；额外等待 61 秒，确认私有池在后端自身 90 秒超时前回收空闲连接，随后新请求成功 |
| 交接与停机 | 通知洪泛、交接期间断连、部分上传、慢读响应和 WebSocket 活动时停机通过；退出时客户端/WebSocket/后端配额全部为 0 |
| 配置 | 已移除的 worker_count、reactor_threads 为 0/65/非整数字符串均启动报错；主版本不存在旧字段和旧默认宏 |
| 故障注入 | reactor 分配失败、部分线程创建失败、事件循环失败、交接/连接分配失败及池条目分配失败，均完成清理或安全退化，后续容量可恢复 |
| Memcheck | 专项套件的 10 个代理进程均 0 errors、退出 0 bytes；检查包括故障注入版本 |
| Helgrind | 同一专项套件 10 个代理进程均无报告的竞争或锁错误；使用工具默认系统库抑制规则，没有添加项目抑制规则 |
| Docker | 镜像构建、默认 Compose 配置解析通过；未启动完整数据库及设备业务栈 |

多线程回归暴露并修复了 EOF 响应完成时发送队列已经排空、没有后续 EPOLLOUT 导致客户端不关闭的时序问题。测试让后端延迟关闭，确保不依赖原先偶然的事件顺序。

补跑 `RPS_TEST_THREADS=4 RPS_TEST_TIMEOUTS=1` 时，曾在同时构建 Docker 镜像期间遇到一次 2 MiB 上传超过测试客户端 8 秒等待上限；日志显示后端发送持续遇到 EAGAIN。镜像构建结束后，原样重跑通过，包括 15 秒空闲超时和超过 30 秒的持续流式响应。未修改等待上限；目前不能确定该次超时的根因，因此不将重跑成功视为已修复这一偶发现象。

## 可复现命令

所有代理测试串行执行，先确认没有其他 `/tmp/rps.pid` 实例：

```sh
make -C rps-server test
RPS_TEST_THREADS=2 make -C rps-server test
RPS_TEST_THREADS=4 make -C rps-server test
make -C rps-server test-multi
RPS_TEST_THREADS=4 RPS_TEST_TIMEOUTS=1 python3 rps-server/tests/test_epoll.py
RPS_TEST_TIMEOUTS=1 make -C rps-server test-multi

RPS_RUNNER='valgrind --leak-check=full --show-leak-kinds=all --track-fds=yes --error-exitcode=99 --log-file=/tmp/rps-memcheck-%p.log' python3 rps-server/tests/test_multireactor.py
RPS_RUNNER='valgrind --tool=helgrind --error-exitcode=99 --log-file=/tmp/rps-helgrind-%p.log' python3 rps-server/tests/test_multireactor.py

# 先在隔离目录检出、构建上面的基线提交，再运行比较。
python3 rps-server/tests/benchmark.py --baseline /path/to/baseline/rps --output /tmp/rps-benchmark.json

docker build -t cedm-rps:multi-reactor-validation rps-server
docker compose config --quiet
```

本机 Docker 构建使用 `--network=host --build-arg HTTP_PROXY --build-arg HTTPS_PROXY` 继承既有网络代理，未修改系统 DNS、Dockerfile 或现有业务服务。故障注入仅存在于 `make rps-test` 创建的测试二进制，正常构建不包含故障开关。

## 性能测量方法

对已提交单线程基线和新版的 1、2、4、8 个事件循环比较，每个场景预热后运行三轮；每轮交替测试各版本。使用独立 Python 后端进程，监听 backlog 512，并关闭后端 Nagle；两个压测进程合计 16 个客户端线程，避免请求生成器与后端共享一个 Python GIL。

短请求和慢连接场景每轮各 200 个请求（正文 1 KiB）；大正文每轮 25 次 2 MiB 下载；WebSocket 每轮 25 个会话，每个会话双向回显 8×64 KiB。慢连接场景另保持 128 条未完成请求头。所有版本的连接额度、后端池额度和日志策略相同。

CPU 时间与自愿/非自愿上下文切换从 `/proc/<pid>/task/*` 累加，覆盖全部代理线程；CPU 成本按完成操作数计算。RSS 使用 VmHWM，fd 数包含池内连接和事件通知资源。另测量压测进程和后端的 CPU 占用，帮助识别非代理瓶颈。CPU 计数受系统时钟粒度限制，短测量不可视为精确到微秒。

首轮采用单个压测进程，观察到压测端接近单核负载，因此改用上述双进程方式重测；首轮数据不作为正式对照结果。正式数据和结果表在本节后记录。

## 三轮对照结果（中位数）

[完整原始数据及中位数](../benchmarks/multireactor.json)包含 60 次测量，全部操作成功；同时保存 p50/p95/p99、用户态/内核态 CPU 时间、上下文切换、RSS 峰值、线程数和 fd 数。WebSocket 的一次操作表示完成一个双向回显会话，其余表示一个 HTTP 请求。

| 场景 | 版本/事件循环数 | 操作/秒 | p95（ms） | CPU ms/操作 | 自愿切换 | 非自愿切换 | RSS 峰值（KiB） |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 短请求 | 基线 | 104.3 | 229.9 | 4.90 | 9 | 339 | 3200 |
| 短请求 | 新版 1 | 99.8 | 198.3 | 5.00 | 6 | 402 | 3072 |
| 短请求 | 新版 2 | 96.1 | 248.9 | 5.70 | 276 | 567 | 3200 |
| 短请求 | 新版 4 | 104.3 | 236.1 | 6.55 | 499 | 658 | 3200 |
| 短请求 | 新版 8 | 83.0 | 336.5 | 6.80 | 738 | 664 | 3892 |
| 大正文 | 基线 | 6.0 | 2793.1 | 105.20 | 35 | 650 | 3712 |
| 大正文 | 新版 1 | 5.7 | 2986.0 | 104.40 | 52 | 777 | 3712 |
| 大正文 | 新版 2 | 7.0 | 2399.3 | 105.60 | 102 | 1282 | 3840 |
| 大正文 | 新版 4 | 7.7 | 2319.0 | 105.60 | 124 | 1662 | 3968 |
| 大正文 | 新版 8 | 7.0 | 2480.3 | 110.00 | 220 | 1694 | 4224 |
| 慢连接 | 基线 | 94.2 | 243.8 | 6.80 | 2 | 409 | 9088 |
| 慢连接 | 新版 1 | 89.7 | 229.3 | 6.65 | 2 | 399 | 9216 |
| 慢连接 | 新版 2 | 84.2 | 352.7 | 7.75 | 239 | 800 | 4992 |
| 慢连接 | 新版 4 | 119.0 | 209.0 | 9.15 | 364 | 889 | 5376 |
| 慢连接 | 新版 8 | 84.3 | 311.0 | 9.85 | 609 | 956 | 6176 |
| WebSocket | 基线 | 12.2 | 1214.6 | 61.60 | 14 | 296 | 4736 |
| WebSocket | 新版 1 | 10.3 | 1630.0 | 62.40 | 13 | 400 | 4864 |
| WebSocket | 新版 2 | 14.7 | 954.1 | 66.00 | 97 | 656 | 4992 |
| WebSocket | 新版 4 | 14.5 | 809.7 | 67.20 | 196 | 949 | 5248 |
| WebSocket | 新版 8 | 13.2 | 1309.4 | 72.80 | 414 | 979 | 5820 |

各列分别取三轮中位数，不保证某一行对应同一次运行。线程数在基线/新版 1/2/4/8 模式分别为 1/1/3/5/9；多线程多出的主线程负责接收连接。

本机进程 CPU affinity 可用 4 个 CPU。4 个事件循环的大正文中位速率为 7.7 次/秒（基线 6.0），慢连接场景为 119.0 次/秒（基线 94.2），但短请求约 104.3 次/秒，与基线接近；短请求 CPU 成本由约 4.90 ms/操作增加至 6.55 ms/操作。8 个事件循环没有稳定优于 4 个。新增线程确实带来额外通知、调度和同步成本，不能声称多线程全面降低 CPU 消耗。

因此保留 reactor_threads=1 为默认值；这些数据只证明本机所测负载下的表现，不设定普遍的最佳线程数。同步日志锁、主接收线程和线性连接查找仍可能限制扩展，均没有在本轮同时替换。

压测进程与后端已分离，发压进一步拆为两个进程；后端监听容量也扩大以避免小 backlog 干扰。该设计降低了 Python 单进程瓶颈，但共享开发环境仍有调度波动，不能仅凭 CPU 未跑满就证明所有非代理瓶颈都被排除，因此不把结果解释为生产最大容量。

本机验证日志位于 /tmp/rps-multi-validation/，基线二进制来自 /tmp/rps-single-epoll-baseline/rps-server/；交付依赖的是基线提交及仓库中的脚本，不依赖临时目录。

## 测量数据的版本管理

`benchmarks/multireactor.json` 是本报告引用的已审核基准数据，随代码提交。临时压测输出放在忽略目录 `rps-server/benchmarks/local/` 或系统临时目录；不要直接覆盖已提交的基准文件。

```sh
mkdir -p rps-server/benchmarks/local
python3 rps-server/tests/benchmark.py --baseline /path/to/baseline/rps --output rps-server/benchmarks/local/run.json
```

需要更新正式基准时，核对测试条件、结果与限制，将选定数据移出 `local/`，并同步更新报告。运行日志与临时结果不作为默认提交内容。
