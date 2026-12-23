# Device Manager 开发指南

适用于本目录及其子目录，配合[根目录指南](../AGENTS.md)使用。先看 [TASKS.md](./TASKS.md) 和 [README](./README.md)。在 Ubuntu 服务目录运行 `.venv/bin/python -m pytest -q` 验证启动。

## 按任务选择依据

- 模块边界与目录见[架构](./docs/01-系统架构设计.md)，实现与并发流程见[详细设计](./docs/03-详细设计.md)。
- 对外兼容性以[接口契约](./docs/02-接口设计.md)为准。表结构核对 [SQL](./sql/init.sql) 和[数据库设计](./docs/04-数据库设计.md)。编码与评审遵循[开发规范](./docs/05-开发规范.md)。
- 设计和实际行为冲突时先定位差异。不要通过静默修改契约或削弱断言来让测试通过。

## 实现边界

1. app/main.py 组装 Sanic 工厂与 Blueprint，lifecycle.py 管理每个进程的资源。通过手动注入提供依赖。不要在导入时创建连接池。
2. modules/ 下按 device、group、device_and_group、command、event、session 组织。HTTP 入口使用 Sanic Extensions 的 `@validate` 配合 Pydantic v2，WebSocket 在 protocols/ 独立校验。业务服务不接收框架请求或消息帧。按需提取 queries.py，不机械创建空层。
3. 写入交给数据拥有方，跨模块查询可显式 JOIN。SQLAlchemy 2.x Async ORM 配合 asyncmy。最外层 Service 管理事务，内层共享同一个 AsyncSession，Repository 不提交。并发任务各用独立会话。禁止长连接长期占用事务。
4. 主键使用显式雪花 ID，外部按字符串传输。逻辑外键由业务事务校验。设备、分组和关系逻辑删除，保留指令与事件。禁止 ORM 自动添加物理外键、级联删除或接管现有库初始化。
5. 北向使用 X-API-Key，设备用 code 和 secret。禁止返回 secret_hash 或记录凭据。API Key 不传给前端。资料更新、启禁用、密钥重置分别处理。
6. Worker 持有真实连接，Redis 持有路由和状态。更新、释放要核对 session_id。Redis 故障时未知状态不能直接当离线。指令持久化后再通知，禁止自动重发，迟到回执不得覆盖终态。
7. app/tasks/ 使用 asyncio 原生调度。每个 Worker 本地检查心跳，protocols/subscriber.py 持续订阅。独立后台单例处理指令超时、状态同步和会话校正。任务入口调用 Service，禁止复制业务逻辑。

## 验收

- 只改文档时核对路径和跨文档约定。SQL 变化时在隔离 MySQL 验证初始化、约束和升级影响。
- 业务变更至少覆盖正常、非法、重复及失败回滚路径。涉及多进程时强制 HTTP 与设备位于不同 Worker，验证重连替换、丢通知和恢复。
- 环境及工具落地后将实测命令补到 README。记录执行结果与未验证范围，不在无应用入口时声称服务已运行。
