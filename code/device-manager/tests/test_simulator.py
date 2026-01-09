import asyncio
import json
import pytest
from simulator import (
    send_ping,
    send_command_response,
    send_status_report,
    receive_messages
)

# ------------------------------
# 模拟 WebSocket 用的 Dummy 类
# ------------------------------
class DummyWebSocket:
    def __init__(self):
        self.sent_messages = []
        self.incoming_messages = asyncio.Queue()

    async def send(self, msg):
        self.sent_messages.append(json.loads(msg))

    async def recv(self):
        return await self.incoming_messages.get()

    # 异步迭代器支持 receive_messages
    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.recv()
        if msg is None:
            raise StopAsyncIteration
        return msg

# ------------------------------
# 测试 PING/PONG 心跳
# ------------------------------
@pytest.mark.asyncio
async def test_ping_pong():
    ws = DummyWebSocket()
    pong_received = asyncio.Event()

    # 模拟 PONG 响应
    async def pong_simulator():
        msg = await ws.recv()
        payload = json.loads(msg)
        assert payload["type"] == "PING"
        await ws.send(json.dumps({"type": "PONG"}))
        pong_received.set()

    ws.incoming_messages.put_nowait(json.dumps({"type": "PING"}))  # 初始化队列
    await asyncio.gather(send_ping(ws), pong_simulator())
    assert pong_received.is_set()

# ------------------------------
# 测试命令响应
# ------------------------------
@pytest.mark.asyncio
async def test_command_response():
    ws = DummyWebSocket()
    await send_command_response(ws, "cmd01", 200, "success")

    assert len(ws.sent_messages) == 1
    msg = ws.sent_messages[0]
    assert msg["type"] == "COMMAND_RESP"
    assert msg["command_id"] == "cmd01"
    assert msg["status"] == 200
    assert msg["message"] == "success"

# ------------------------------
# 测试状态上报
# ------------------------------
@pytest.mark.asyncio
async def test_status_report():
    ws = DummyWebSocket()
    await send_status_report(ws, "FAULT", "network_glitch")

    assert len(ws.sent_messages) == 1
    msg = ws.sent_messages[0]
    assert msg["type"] == "STATUS_REPORT"
    assert msg["status"] == "FAULT"
    assert msg["reason"] == "network_glitch"

# ------------------------------
# 测试 receive_messages 处理 COMMAND
# ------------------------------
@pytest.mark.asyncio
async def test_receive_command_handling():
    ws = DummyWebSocket()
    ws.incoming_messages.put_nowait(json.dumps({
        "type": "COMMAND",
        "command_id": "cmd02",
        "command_type": "LOCK",
        "value": None
    }))

    # run receive_messages 直到队列为空
    task = asyncio.create_task(receive_messages(ws))
    await asyncio.sleep(0.1)
    task.cancel()

    # 确认 COMMAND_RESP 已发送
    found = any(msg.get("type") == "COMMAND_RESP" for msg in ws.sent_messages)
    assert found

# ------------------------------
# 测试 receive_messages 处理 PONG
# ------------------------------
@pytest.mark.asyncio
async def test_receive_pong_handling():
    ws = DummyWebSocket()
    from simulator import PONG_RECEIVED, MISSED_PONG_COUNT

    # 初始化
    PONG_RECEIVED.clear()
    global MISSED_PONG_COUNT
    MISSED_PONG_COUNT = 1

    ws.incoming_messages.put_nowait(json.dumps({"type": "PONG"}))

    task = asyncio.create_task(receive_messages(ws))
    await asyncio.sleep(0.1)
    task.cancel()

    assert PONG_RECEIVED.is_set()
    assert MISSED_PONG_COUNT == 0

# ------------------------------
# 测试异常关闭连接
# ------------------------------
@pytest.mark.asyncio
async def test_receive_messages_exception():
    ws = DummyWebSocket()

    # 放一个非 JSON 消息，触发异常
    ws.incoming_messages.put_nowait("INVALID_JSON")

    from simulator import STOP_FLAG
    STOP_FLAG.clear()
    task = asyncio.create_task(receive_messages(ws))
    await asyncio.sleep(0.1)
    task.cancel()

    assert STOP_FLAG.is_set()

