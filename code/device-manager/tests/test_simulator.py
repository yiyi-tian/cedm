import pytest
from datetime import datetime, timedelta, timezone
from services.device_service import DeviceService # 假设您的服务类
from storage.event_storage import event_storage # 假设您的日志存储模块

# -----------------
# 模拟外部依赖：Storage 和 event_storage
# -----------------

# 模拟一个注册且在线的设备数据
MOCK_DEVICE_ID = "DEV-001"
MOCK_SECRET = "secret-key"
MOCK_ONLINE_DEVICE = {
    "device_id": MOCK_DEVICE_ID,
    "secret_key": MOCK_SECRET,
    "status": "ONLINE",
    "last_heartbeat": datetime.now(timezone.utc).isoformat(),
    "config": {"firmware": "v1.2"}
}

@pytest.fixture
def mock_storage(mocker):
    """模拟 DeviceService 中使用的 storage 接口"""
    mock_storage_obj = mocker.MagicMock()
    # 模拟 load_device_with_secret 成功找到设备
    mock_storage_obj.load_device_with_secret.return_value = MOCK_ONLINE_DEVICE.copy()
    
    # 将 mock 对象注入到 DeviceService 类中
    mocker.patch('services.device_service.DeviceService.storage', mock_storage_obj)
    
    return mock_storage_obj

@pytest.fixture
def mock_event_storage(mocker):
    """模拟事件日志存储接口"""
    mock_event_storage_obj = mocker.MagicMock()
    # 模拟 log 方法
    mocker.patch('services.device_service.event_storage', mock_event_storage_obj)
    return mock_event_storage_obj

# -----------------
# 单元测试用例
# -----------------

def test_heartbeat_updates_timestamp_and_status(mock_storage, mock_event_storage):
    """测试常规心跳：应更新时间戳，状态保持 ONLINE"""
    
    # 1. 准备数据：模拟设备发送的时间戳 (2秒前)
    client_send_time = datetime.now() - timedelta(seconds=2)
    payload = {"timestamp": client_send_time.timestamp(), "type": "PING"}
    
    # 2. 执行心跳方法
    response = DeviceService.heartbeat(MOCK_DEVICE_ID, payload)
    
    # 3. 断言响应结果
    assert response["status"] == "ONLINE"
    assert "heartbeat received" in response["msg"]
    
    # 4. 断言存储层操作：检查设备数据是否被更新
    updated_device = mock_storage.update_device.call_args[0][0]
    assert updated_device["status"] == "ONLINE"
    assert updated_device["last_heartbeat"] > MOCK_ONLINE_DEVICE["last_heartbeat"]
    
    # 5. 断言日志操作：检查是否记录了事件和延迟
    mock_event_storage.log.assert_called_once()
    log_call = mock_event_storage.log.call_args[1]
    assert log_call['device_id'] == MOCK_DEVICE_ID
    assert 'Latency' in log_call['detail_msg']
    assert log_call['latency_sec'] is not None

def test_heartbeat_brings_offline_device_online(mock_storage, mock_event_storage):
    """测试设备从 OFFLINE 恢复 ONLINE 的场景"""
    
    # 1. 准备数据：修改模拟设备的初始状态为 OFFLINE
    offline_device_data = MOCK_ONLINE_DEVICE.copy()
    offline_device_data["status"] = "OFFLINE"
    mock_storage.load_device_with_secret.return_value = offline_device_data
    
    payload = {"timestamp": datetime.now().timestamp()}
    
    # 2. 执行心跳方法
    response = DeviceService.heartbeat(MOCK_DEVICE_ID, payload)
    
    # 3. 断言状态变更
    assert response["status"] == "ONLINE"
    
    # 4. 断言存储层：检查 update_device 中的状态是否为 ONLINE
    updated_device = mock_storage.update_device.call_args[0][0]
    assert updated_device["status"] == "ONLINE"

def test_heartbeat_fails_for_unknown_device():
    """测试心跳认证失败的场景"""
    
    # 模拟存储层返回 None (找不到设备)
    class MockStorage:
        def load_device_with_secret(self, device_id):
            return None
        def update_device(self, d):
            pass
        
    DeviceService.storage = MockStorage()
    
    response = DeviceService.heartbeat("UNKNOWN-001", {})
    
    # 断言结果
    assert "error" in response
    assert "device not found" in response["error"]
