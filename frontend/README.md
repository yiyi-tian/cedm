# 指标可视化前端

原生 HTML、CSS 和 JavaScript 实现的“单位时间各连接 TCP 重传事件次数”观察台。目前提供网络指标页面，尚未实现设备管理控制台；不依赖 npm 构建或外部 CDN。

## 文件职责

- `index.html`：页面结构与筛选控件。
- `style.css`：布局与样式。
- `app.js`：指标读取、连接筛选及曲线绘制。

## 启动与数据接口

静态文件仍由 `observability/src/dashboard.py` 提供，前端移动到本目录不改变运行方式。从仓库根目录执行：

```sh
sudo python3 observability/src/monitor.py \
  | python3 observability/src/dashboard.py
```

浏览器访问 `http://127.0.0.1:8765`。采集器需先构建，并具备所需权限及运行中的目标服务；完整前提见 [observability README](../observability/README.md#配置与启动)。只有采集器需要特权，展示服务以普通用户运行。

页面每秒请求同源只读接口 `/api/snapshot`，使用 `schema_version=2` 数据。直接打开 HTML 或仅启动普通静态文件服务器不能提供该接口。展示服务默认仅监听本机，支持 `--port` 调整端口。

指标定义、窗口有效性及图表交互说明统一维护在[阅读图表](../observability/README.md#阅读图表)与[数据接口](../observability/README.md#数据接口)，前端不重新计算内核事件统计。

## 验证

从仓库根目录运行：

```sh
make -C observability test
python3 observability/tests/browser_check.py
```

第一条验证指标处理逻辑；第二条是浏览器验收，额外需要 Python Playwright 及其 Chromium 运行环境。测试使用本地生成的数据，不需要部署 eBPF 采集器。日常使用页面不需要安装 Playwright。
