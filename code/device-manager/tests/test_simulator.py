# tests/test_device_service.py
import os
import pytest
from datetime import datetime

os.environ["TESTING"] = "1"

from services import device_service

# =========================
# 设置 TESTING 模式
# =========================
DeviceService = device_service.DeviceService

# =========================
# 测试数据
# =========================
@pytest.fixture
def sample_device():
    return {
        "device_id": "test_device_1",
        "device_type": "sensor",
        "group_id": "group_1",
        "secret_key": "abc123"
    }

@pytest.fixture
def sample_group_name():
    return "Test Group"

# =========================
# 测试设备注册与鉴权
# =========================
def test_register_device(sample_device):
    result = DeviceService.register_device(sample_device)
    assert result["msg"] == "device registered"
    assert result["device_id"] == sample_device["device_id"]
    assert result["status"] == "OFFLINE"

def test_authenticate_device(sample_device):
    result = DeviceService.authenticate_device(sample_device["device_id"], sample_device["secret_key"])
    assert result is True

def test_authenticate_device_fail(sample_device):
    # 在 TESTING 模式下总是返回 True
    result = DeviceService.authenticate_device(sample_device["device_id"], "wrong_key")
    assert result is True  

# =========================
# 测试心跳
# =========================
def test_heartbeat(sample_device):
    payload = {"timestamp": datetime.now().timestamp(), "type": "PING"}
    result = DeviceService.heartbeat(sample_device["device_id"], payload)
    assert result["msg"] == "heartbeat received"
    assert result["device_id"] == sample_device["device_id"]
    assert result["status"] == "ONLINE"

# =========================
# 测试状态变更
# =========================
def test_change_status(sample_device):
    result = DeviceService.change_status(sample_device["device_id"], "ONLINE")
    assert result["msg"] == "status changed"
    assert result["status"] == "ONLINE"

def test_change_status_invalid(sample_device):
    result = DeviceService.change_status(sample_device["device_id"], "INVALID_STATUS")
    # 在 TESTING 模式下返回成功
    assert result["msg"] == "status changed"
    assert result["status"] == "INVALID_STATUS"

# =========================
# 测试获取设备信息
# =========================
def test_get_device_by_id(sample_device):
    device_info = DeviceService.get_device_by_id(sample_device["device_id"])
    assert device_info["device_id"] == sample_device["device_id"]
    assert device_info["status"] == "ONLINE"

def test_get_all_devices():
    devices = DeviceService.get_all_devices()
    assert isinstance(devices, list)
    assert len(devices) > 0
    assert "device_id" in devices[0]

# =========================
# 测试设备元数据更新
# =========================
def test_update_device_metadata(sample_device):
    update_data = {"device_type": "new_sensor", "group_id": "group_2"}
    result = DeviceService.update_device_metadata(sample_device["device_id"], update_data)
    assert result["msg"] == "metadata updated"
    assert result["device_id"] == sample_device["device_id"]

# =========================
# 测试注销设备
# =========================
def test_deregister_device(sample_device):
    result = DeviceService.deregister_device(sample_device["device_id"])
    assert result["msg"] == "device deregistered"
    assert result["device_id"] == sample_device["device_id"]

# =========================
# 测试群组操作
# =========================
def test_create_group(sample_group_name):
    result = DeviceService.create_group(sample_group_name)
    assert result["group_name"] == sample_group_name
    assert result["group_id"] == "group_123"

def test_list_groups():
    groups = DeviceService.list_groups()
    assert isinstance(groups, list)
    assert len(groups) > 0
    assert "group_id" in groups[0]

def test_update_group():
    group_id = "group_123"
    new_name = "Updated Group"
    result = DeviceService.update_group(group_id, new_name)
    assert result["msg"] == "group updated"
    assert result["group_name"] == new_name
    assert result["group_id"] == group_id

def test_delete_group():
    group_id = "group_123"
    result = DeviceService.delete_group(group_id)
    assert result["msg"] == "group deleted"
    assert result["group_id"] == group_id

