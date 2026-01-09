# tests/test_simulator.py
import sys
from unittest.mock import MagicMock, patch
import pytest
from datetime import datetime, timedelta, timezone

# -----------------
# 1️⃣ Mock 所有数据库相关类和 mysql.connector，必须在 import DeviceService 前
# -----------------
mock_mysql_connect = MagicMock()
sys.modules['mysql.connector'] = MagicMock(connect=mock_mysql_connect)

mock_event_storage_class = MagicMock()
mock_db_storage_class = MagicMock()
mock_group_storage_class = MagicMock()

with patch.dict('sys.modules', {
    'storage.event_storage': MagicMock(EventStorage=mock_event_storage_class),
    'storage.db_storage': MagicMock(DBStorage=mock_db_storage_class),
    'storage.group_storage': MagicMock(GroupStorage=mock_group_storage_class),
}):
    # -----------------
    # 2️⃣ 导入 DeviceService
    # -----------------
    from services.device_service import DeviceService

# -----------------
# 3️⃣ 测试数据
# -----------------
MOCK_DEVICE_ID = "DEV-001"
MOCK_SECRET = "secret-key"
MOCK_ONLINE_DEVICE = {
    "device_id": MOCK_DEVICE_ID,
    "secret_key": MOCK_SECRET,
    "status": "ONLINE",
    "last_heartbeat": datetime.now(timezone.utc).isoformat(),
    "device_type": "sensor",
    "group_id": None,
    "config": {"firmware": "v1.2"}
}

# -----------------
# 4️⃣ Fixtures
# -----------------
@pytest.fixture
def mock_storage(mocker):
    """模拟 DeviceService.storage"""
    mock_storage_obj = mocker.MagicMock()
    mock_storage_obj.load_device_with_secret.return_value = MOCK_ONLINE_DEVICE.copy()
    mocker.patch('services.device_service.DeviceService.storage', mock_storage_obj)
    return mock_storage_obj

@pytest.fixture
def mock_event_storage(mocker):
    """模拟 DeviceService.event_storage"""
    mock_event = mocker.MagicMock()
    mocker.patch('services.device_service.event_storage', mock_event)
    return mock_event

# -----------------
# 5️⃣ 单元测试用例
# -----------------

def test_heartbeat_updates_timestamp_and_status(mock_storage, mock_event_storage):
    """测试常规心跳：应更新时间戳，状态保持 ONLINE"""
    client_send_time = datetime.now() - timedelta(seconds=2)
    payload = {"timestamp": client_send_time.timestamp(), "type": "PING"}

    response = DeviceService.heartbeat(MOCK_DEVICE_ID, payload)

    assert response["status"] == "ONLINE"
    assert "heartbeat received" in response["msg"]
    
    updated_device = mock_storage.update_device.call_args[0][0]
    assert updated_device["status"] == "ONLINE"
    assert updated_device["last_heartbeat"] > MOCK_ONLINE_DEVICE["last_heartbeat"]
    
    mock_event_storage.log.assert_called_once()
    log_call = mock_event_storage.log.call_args[1]
    assert log_call['device_id'] == MOCK_DEVICE_ID
    assert 'Latency' in log_call['detail_msg']
    assert log_call['latency_sec'] is not None

def test_heartbeat_brings_offline_device_online(mock_storage, mock_event_storage):
    """测试设备从 OFFLINE 恢复 ONLINE 的场景"""
    offline_device_data = MOCK_ONLINE_DEVICE.copy()
    offline_device_data["status"] = "OFFLINE"
    mock_storage.load_device_with_secret.return_value = offline_device_data
    
    payload = {"timestamp": datetime.now().timestamp()}
    response = DeviceService.heartbeat(MOCK_DEVICE_ID, payload)

    assert response["status"] == "ONLINE"
    updated_device = mock_storage.update_device.call_args[0][0]
    assert updated_device["status"] == "ONLINE"

def test_heartbeat_fails_for_unknown_device():
    """测试心跳认证失败的场景"""
    class MockStorage:
        def load_device_with_secret(self, device_id):
            return None
        def update_device(self, d):
            pass
        
    DeviceService.storage = MockStorage()
    
    response = DeviceService.heartbeat("UNKNOWN-001", {})
    assert "error" in response
    assert "device not found" in response["error"]

def test_change_status_valid(mock_storage, mock_event_storage):
    """测试合法状态变更"""
    response = DeviceService.change_status(MOCK_DEVICE_ID, "OFFLINE", reason="test")
    assert response["status"] == "OFFLINE"
    updated_device = mock_storage.update_device.call_args[0][0]
    assert updated_device["status"] == "OFFLINE"
    mock_event_storage.log.assert_called()

def test_change_status_invalid(mock_storage):
    """测试非法状态变更"""
    # 假设当前 ONLINE，不允许直接变成 REPAIRED（不存在）
    response = DeviceService.change_status(MOCK_DEVICE_ID, "RETIRED")
    assert "error" in response
    assert response["error"] == "Invalid state transition"

def test_get_device_by_id(mock_storage):
    """测试获取设备信息，不暴露 secret_key"""
    device = DeviceService.get_device_by_id(MOCK_DEVICE_ID)
    assert device["device_id"] == MOCK_DEVICE_ID
    assert "secret_key" not in device

