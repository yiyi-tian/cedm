# 单位时间各连接 TCP 重传事件次数

独立 eBPF 采集器与实时本地图表。对每个发送端 TCP 连接，统计连续固定窗口内的重传事件次数，默认窗口为 **5 秒**。纵轴为**重传事件次数（次）**，每个点对应一个固定窗口；不除以窗口时长。

分别展示 RPS → 客户端、RPS → 设备管理服务、设备管理服务 → RPS 三个方向。不同连接以不同颜色显示，只展示发生过重传的连接。仅在内存保留最近 30 分钟，展示进程重启后历史清空。

## 环境与构建

支持本机已验证的 Linux 6.8、64 位 tracepoint 布局、IPv4 和单机 Docker bridge。两个服务各自使用独立网络命名空间，监听端点专用于对应服务；仅匹配配置选定的网络地址。不统计握手、客户端发送方向或 IPv6，不做 HTTP 请求级归因。

需要 GCC、Clang（含 BPF target）、GNU Make、bpftool、libbpf 开发库、pkg-config、Python 3 和本地 Docker CLI。主机需要 BTF 与可读 tracefs。

```sh
make -C observability
```

生成的头文件、BPF 对象和可执行文件位于忽略目录 `build/`。

## 配置与启动

编辑 [monitor.json](config/monitor.json)：

| 参数 | 默认值及含义 |
| --- | --- |
| `rps_container` | `rps`，RPS 容器名 |
| `service_container` | `device-manager`，业务服务容器名 |
| `network` | null；只有两容器共享网络唯一时才自动选择 |
| `rps_port` | 8001，容器内监听端口 |
| `service_port` | 8000，容器内业务端口 |
| `window_seconds` | 5；允许 1～1800 的整数，修改后重启采集 |

从仓库根目录运行：

```sh
sudo python3 observability/src/monitor.py \
  | python3 observability/src/dashboard.py
```

浏览器打开 **http://127.0.0.1:8765**。展示程序以普通用户运行，只监听本机，支持 `--port` 改端口。页面无需外部 CDN 或前端构建工具；中文字体使用浏览器所在系统的字体。

也可以仅查看 JSON Lines：

```sh
sudo python3 observability/src/monitor.py --config observability/config/monitor.json
```

采集权限需覆盖 BPF、tracefs、容器发现和 `/proc/<pid>/ns/net`。程序不自动提权、挂载 tracefs或启动业务容器。主机锁 `/run/cedm-tcp-retransmit.lock` 避免公开入口重复运行。Ctrl+C 或 SIGTERM 停止采集并卸载自身 BPF 对象，不停止业务容器。

## 阅读图表

- 横轴为连续时间，完整窗口点位位于窗口结束时间；纵轴为整数重传次数。
- 空心点和虚线表示窗口仍在进行，次数可能继续增加。
- 每图默认选中最近发生重传的 10 条连接；通过图例调整，支持 IP/端口/编号筛选、时间范围和暂停滚动。
- 图例同时显示四元组和生命周期编号。同一四元组被新连接复用时会出现新曲线；后端池复用和同一 TCP 连接内的多个请求仍属于原曲线。
- 首次观测前不补零，连接结束后不继续画零值。首尾窗口通过悬浮提示显示实际观测覆盖范围。
- 已观察连接在采集健康、仍在观测期间没有重传，窗口才显示零。
- 事件丢失时整个受影响采集周期标为不完整、曲线断开，已收到次数只作为下界展示。采集重启开启新周期，不拼接旧连接。
- 采集输入结束或超时后停止补零，已有历史仍可查看。

## 数据接口

当前输出为 **`schema_version=2`**，替换旧的三方向累计速率结构。主要记录为：

| type | 内容 |
| --- | --- |
| `epoch` | 采集周期、单调时钟起点、墙上时间对应关系、窗口宽度 |
| `connection` | 连接编号、方向、netns、四元组、首次观测和结束时间 |
| `window` | 连接编号、窗口序号/起止时间、整数 count、count_unit=events、window_seconds、有效性、是否完整及覆盖范围 |
| `heartbeat` | 最近健康采集时间；无重传时仍发送 |
| `invalidate` | 整个周期不完整的原因，不能把已收到次数当作完整值 |
| `end` / `status` | 采集停止或启动检查失败 |

`epoch + connection_id` 唯一标识曲线。所有分桶在 Python 中使用整数纳秒运算；页面墙上时间仅用于显示。事件按实际发生时间归窗，延迟事件可更新已结束窗口。原始事件只在内部管道传输，不长期保存。

前端静态文件位于仓库根目录的 [`frontend/`](../frontend/)，由 `src/dashboard.py` 提供静态文件服务。展示服务提供只读 `/api/snapshot`，浏览器每秒读取；网络请求处理不直接执行 BPF 或业务操作。临时采样放在忽略的 `logs/`，不要提交运行日志。

## 验证

以下特权测试**串行**运行，避免独立参考 tracefs 捕获另一个测试产生的相同测试地址流量：

```sh
make -C observability test
sudo python3 observability/tests/integration.py
sudo python3 observability/tests/resource_limits.py
sudo python3 observability/tests/supervisor_integration.py
make -C rps-server
sudo python3 observability/tests/proxy_integration.py
```

测试只对自建 netns/veth 注入故障。真实代理联调要求同一 PID 命名空间没有其他 RPS 实例。浏览器验收脚本 `tests/browser_check.py` 额外需要 Playwright 与 Chromium，仅是测试依赖，运行图表不需要它们。

内部测试可用 `CEDM_TEST_RING_BYTES`（4096～8388608 的二次幂）及 `CEDM_TEST_CONNECTION_CAPACITY`（1～4096）降低采集核心容量；这些参数用于故障测试，不应在日常运行中设置。

设计、资源边界与验证结果见 [指标说明](docs/tcp-retransmit.md)。协作规则见 [AGENTS.md](../AGENTS.md)，许可证现状见 [根 README](../README.md#许可证)。BPF 的 GPL 字段用于内核 helper 兼容性声明，不替代仓库许可证。

## 课堂口径与模块职责

“单位时间”表示配置好的固定统计窗口，不表示把次数除以秒数。以 5 秒为例：连接 A 在 `[0, 5)` 秒发生 3 次重传，连接 B 发生 1 次，两个点分别是 **3 次、1 次**，而不是 0.6 次/秒、0.2 次/秒。同一事件落在 5 秒边界时计入下一个窗口。默认每秒刷新页面只是展示频率，不改变统计窗口。

当前只登记发生过目标重传的连接；不枚举从未重传的健康连接。因此图中没有某条连接，不能直接解读为其已被完整监控且重传次数为零。指标按连接生命周期编号区分，同一四元组被复用时不会合并历史。

- `bpf/retransmit.bpf.c`：内核事件、时间戳、方向和连接身份采集。
- `src/collector.c`：加载 BPF 并向用户态输出事件。
- `src/monitor.py`：服务发现、采集进程监管及 JSON Lines 输出。
- `src/metrics.py`：依据事件时间，按连接进行固定窗口计数。
- `src/dashboard.py`：普通用户运行的展示后端，维护历史并提供只读 API；目前也提供静态资源服务，适合保留在本模块。
- [`frontend/`](../frontend/README.md)：浏览器执行的 HTML、CSS 和 JavaScript。页面移动不要求将指标历史处理和 API 一起移到前端目录。

`window` 记录增加 `count_unit` 和 `window_seconds` 两个说明字段，保留 schema v2 与原有 `count` 含义，现有读取者可忽略新增字段。
