from sanic import Blueprint
from sanic.response import json
from services.device_service import DeviceService
from services.websocket_service import publish_command
from storage.redis_client import RedisClient

device_bp = Blueprint("device", url_prefix="/devices")
group_bp = Blueprint("group", url_prefix="/groups")

# bp for test
test_bp = Blueprint("test", url_prefix="/test")

# =========================
# Device APIs
# =========================

@device_bp.get("/")
async def list_devices(request):
    devices = await DeviceService.list_devices()
    return json(devices)


@device_bp.post("/")
async def register_device(request):
    data = request.json or {}
    result = await DeviceService.register_device(data)

    status = 400 if "error" in result else 200
    return json(result, status=status)


@device_bp.get("/<device_id>")
async def get_device_detail(request, device_id):
    device = await DeviceService.get_device_by_id(device_id)

    if not device:
        return json({"error": "device not found"}, status=404)

    device.pop("secret_key", None)
    return json(device)


@device_bp.put("/<device_id>")
async def update_device_metadata(request, device_id):
    data = request.json or {}
    result = await DeviceService.update_device_metadata(device_id, data)

    status = 404 if "error" in result else 200
    return json(result, status=status)


@device_bp.delete("/<device_id>")
async def deregister_device(request, device_id):
    result = await DeviceService.deregister_device(device_id)

    status = 404 if "error" in result else 200
    return json(result, status=status)


# =========================
# 心跳（REST备用）
# =========================
@device_bp.post("/<device_id>/heartbeat")
async def heartbeat(request, device_id):
    data = request.json or {}
    result = await DeviceService.heartbeat(device_id, data)
    return json(result)


# =========================
# 设备事件
# =========================
@device_bp.get("/<device_id>/events")
async def get_device_events(request, device_id):
    es = await DeviceService.get_event_storage()
    if not es:
        return json([])

    events = await es.query_by_device(device_id)
    return json(events)


# =========================
# 状态变更
# =========================
@device_bp.post("/<device_id>/status")
async def update_device_status(request, device_id):
    data = request.json or {}

    new_status = data.get("status")
    if not new_status:
        return json({"error": "status required"}, status=400)

    result = await DeviceService.change_status(
        device_id,
        new_status,
        data.get("reason", "")
    )

    status = 404 if "error" in result else 200
    return json(result, status=status)


# =========================
# 🚀 单设备命令（修复版）
# =========================
@device_bp.post("/<device_id>/command")
async def send_command(request, device_id):
    data = request.json or {}
    command_type = data.get("command_type")
    value = data.get("value")

    if not command_type:
        return json({"error": "command_type required"}, status=400)

    # 检查设备存在
    device = await DeviceService.get_device_by_id(device_id)
    if not device:
        return json({"error": "device not found"}, status=404)

    command_id = await publish_command(
        request.app,
        device_id,
        command_type,
        value
    )

    if not command_id:
        return json({"error": "device offline"}, status=503)

    es = await DeviceService.get_event_storage()
    if es:
        await es.log(device_id, "COMMAND_SENT", command_type)

    return json({
        "msg": "command sent",
        "command_id": command_id
    })


# =========================
# Group APIs
# =========================

@group_bp.post("/")
async def create_group(request):
    data = request.json or {}
    name = data.get("group_name")

    if not name:
        return json({"error": "group_name required"}, status=400)

    gs = await DeviceService.get_group_storage()
    result = await gs.create_group(name)

    return json(result)


@group_bp.get("/")
async def list_groups(request):
    gs = await DeviceService.get_group_storage()
    groups = await gs.list_groups()
    return json(groups)


@group_bp.put("/<group_id>")
async def update_group(request, group_id):
    data = request.json or {}
    name = data.get("group_name")

    if not name:
        return json({"error": "group_name required"}, status=400)

    gs = await DeviceService.get_group_storage()
    success = await gs.update_group(group_id, name)

    if not success:
        return json({"error": "group not found"}, status=404)

    return json({"msg": "group updated"})


@group_bp.delete("/<group_id>")
async def delete_group(request, group_id):
    gs = await DeviceService.get_group_storage()
    success = await gs.delete_group(group_id)

    if not success:
        return json({"error": "group not found"}, status=404)

    return json({"msg": "group deleted"})


# =========================
# Group 设备列表
# =========================
@group_bp.get("/<group_id>/devices")
async def get_group_devices(request, group_id):
    r = RedisClient.get()

    device_ids = await r.smembers(f"group:{group_id}:devices")

    return json({
        "group_id": group_id,
        "devices": list(device_ids)
    })

# =======================
# 测试反向代理服务
# =======================
@test_bp.get("/proxy")
async def test_proxy(request):
    # 测试反向代理服务是否正常工作
    return json({
        "client_ip": request.ip,
        "user_agent": request.headers.get("User-Agent"),
        "accept": request.headers.get("Accept"),
        "x_forwarded_for": request.headers.get("X-Forwarded-For"),
        "x_real_ip": request.headers.get("X-Real-IP"),
        "x_forwarded_host": request.headers.get("X-Forwarded-Host"),
        "host": request.headers.get("Host"),
        "x_forwarded_proto": request.headers.get("X-Forwarded-Proto"),
    })