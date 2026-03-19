from sanic import Blueprint
from sanic.response import json
from services.device_service import DeviceService
from services.websocket_service import publish_command

device_bp = Blueprint("device", url_prefix="/devices")
group_bp = Blueprint("group", url_prefix="/groups")


# =========================
# Device APIs
# =========================

@device_bp.get("/")
async def list_devices(request):
    devices = DeviceService.list_devices()
    return json(devices)


@device_bp.post("/")
async def register_device(request):
    data = request.json
    result = DeviceService.register_device(data)
    return json(result)


@device_bp.put("/<device_id>")
async def update_device_metadata(request, device_id):
    data = request.json or {}
    result = DeviceService.update_device_metadata(device_id, data)

    if "error" in result:
        return json(result, status=404)

    return json(result)


@device_bp.delete("/<device_id>")
async def deregister_device(request, device_id):
    result = DeviceService.deregister_device(device_id)

    if "error" in result:
        return json(result, status=404)

    return json(result)


@device_bp.get("/<device_id>")
async def get_device_detail(request, device_id):
    device = DeviceService.get_device_by_id(device_id)

    if device:
        response_data = device.copy()
        response_data.pop("secret_key", None)
        return json(response_data)

    return json({"error": "device not found"}, status=404)


@device_bp.post("/<device_id>/heartbeat")
async def heartbeat(request, device_id):
    data = request.json or {}
    result = DeviceService.heartbeat(device_id, data)
    return json(result)


@device_bp.get("/<device_id>/events")
async def get_device_events(request, device_id):
    es = DeviceService.get_event_storage()

    if not es:
        return json([])  # TESTING 模式

    events = es.query_by_device(device_id)
    return json(events)


@device_bp.post("/<device_id>/status")
async def update_device_status(request, device_id):
    data = request.json or {}
    new_status = data.get("status")
    reason = data.get("reason", "")

    if not new_status:
        return json({"error": "status required"}, status=400)

    result = DeviceService.change_status(device_id, new_status, reason)
    return json(result)


# =========================
# Group APIs
# =========================

@group_bp.post("/")
async def create_group(request):
    data = request.json
    group_name = data.get("group_name")

    if not group_name:
        return json({"error": "group_name required"}, status=400)

    result = DeviceService.create_group(group_name)
    return json(result)


@group_bp.get("/")
async def list_groups(request):
    groups = DeviceService.list_groups()
    return json(groups)


@group_bp.put("/<group_id>")
async def update_group(request, group_id):
    data = request.json
    new_group_name = data.get("group_name")

    if not new_group_name:
        return json({"error": "group_name required"}, status=400)

    result = DeviceService.update_group(group_id, new_group_name)

    if "error" in result:
        return json(result, status=404)

    return json(result)


@group_bp.delete("/<group_id>")
async def delete_group(request, group_id):
    result = DeviceService.delete_group(group_id)

    if "error" in result:
        return json(result, status=404)

    return json(result)


# =========================
# Command API（WebSocket联动）
# =========================

@device_bp.post("/<device_id>/command")
async def send_command(request, device_id):
    data = request.json or {}
    command_type = data.get("command_type")
    value = data.get("value")

    if not command_type:
        return json({"error": "command_type required"}, status=400)

    # 1️⃣ 校验设备是否存在
    devices = DeviceService.list_devices()
    if not any(d["device_id"] == device_id for d in devices):
        return json({"error": "device not registered"}, status=404)

    # 2️⃣ 发送命令
    command_id = publish_command(device_id, command_type, value)

    if not command_id:
        return json({"error": "device not connected via WebSocket"}, status=503)

    # 3️⃣ 记录事件
    es = DeviceService.get_event_storage()
    if es:
        es.log(
            device_id,
            "COMMAND_SENT",
            f"type={command_type}, value={value}"
        )

    return json({
        "msg": "command sent",
        "command_id": command_id,
        "device_id": device_id
    })