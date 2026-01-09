# tests/test_simulator.py
import pytest
from unittest.mock import MagicMock, patch
from datetime import datetime, timedelta, timezone

MOCK_DEVICE_ID = "DEV-001"
MOCK_SECRET = "secret-key"

@pytest.fixture(autouse=True)
def patch_storage_and_event():
    """Patch DBStorage and EventStorage globally in device_service"""
    with patch("services.device_service.DBStorage") as MockDB, \
         patch("services.device_service.EventStorage") as MockEvent:

        mock_storage = MockDB.return_value
        mock_event_storage = MockEvent.return_value

        # 模拟数据库返回设备
        mock_storage.load_device_with_secret.return_value = {
            "device_id": MOCK_DEVICE_ID,
            "secret_key": MOCK_SECRET,
            "status": "ONLINE",
            "last_heartbeat": datetime.now(timezone.utc).isoformat(),
            "device_type": "sensor",
            "group_id": None,
        }

        # 替换模块内全局对象
        import services.device_service as ds
        ds.storage = mock_storage
        ds.event_storage = mock_event_storage

        yield mock_storage, mock_event_storage

def test_heartbeat_updates_timestamp_and_status():
    import services.device_service as ds
    mock_storage, mock_event_storage = ds.storage, ds.event_storage

    payload = {"timestamp": (datetime.now(timezone.utc) - timedelta(seconds=2)).timestamp(),
               "type": "PING"}
    response = ds.DeviceService.heartbeat(MOCK_DEVICE_ID, payload)

    assert response["status"] == "ONLINE"
    assert "heartbeat received" in response["msg"]
    updated_device = mock_storage.update_device.call_args[0][0]
    assert updated_device["status"] == "ONLINE"
    assert "last_heartbeat" in updated_device
    mock_event_storage.log.assert_called_once()

def test_heartbeat_brings_offline_device_online():
    import services.device_service as ds
    mock_storage, mock_event_storage = ds.storage, ds.event_storage

    mock_storage.load_device_with_secret.return_value["status"] = "OFFLINE"
    payload = {"timestamp": datetime.now(timezone.utc).timestamp()}

    response = ds.DeviceService.heartbeat(MOCK_DEVICE_ID, payload)
    assert response["status"] == "ONLINE"
    updated_device = mock_storage.update_device.call_args[0][0]
    assert updated_device["status"] == "ONLINE"
    mock_event_storage.log.assert_called()

def test_change_status_valid():
    import services.device_service as ds
    mock_storage, mock_event_storage = ds.storage, ds.event_storage

    # ONLINE -> OFFLINE 是有效转换
    response = ds.DeviceService.change_status(MOCK_DEVICE_ID, "OFFLINE", reason="test")
    assert response["status"] == "OFFLINE"
    updated_device = mock_storage.update_device.call_args[0][0]
    assert updated_device["status"] == "OFFLINE"
    mock_event_storage.log.assert_called()

def test_change_status_invalid():
    import services.device_service as ds
    mock_storage, mock_event_storage = ds.storage, ds.event_storage

    # 尝试无效转换 OFFLINE -> RETIRED
    mock_storage.load_device_with_secret.return_value["status"] = "ONLINE"
    response = ds.DeviceService.change_status(MOCK_DEVICE_ID, "INVALID_STATUS")
    assert "error" in response
    assert response["error"] == "Invalid state transition"

def test_get_device_by_id():
    import services.device_service as ds
    mock_storage, _ = ds.storage, ds.event_storage

    device = ds.DeviceService.get_device_by_id(MOCK_DEVICE_ID)
    assert device["device_id"] == MOCK_DEVICE_ID
    assert "secret_key" not in device

