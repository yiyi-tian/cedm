# Cloud-Edge-Device-Managemant

进阶试挑战性综合项目Ⅰ（Linux网络编程）

云边端协同的设备管理

异步数据库 + Redis缓存

cd cedm/code/device-manaager 

docker compose up --build 一键容器化部署

curl -X POST http://localhost:8000/devices -H 'Content-Type: application/json' -d '{"device_id": "bike001", "device_type": "BIKE","secret_key": "my_secure_key","group_id": "28a18ae6"}'

curl -X POST http://localhost:8000/groups -H 'Content-Type: application/json' -d '{"group_name": "group001"}'

curl -X GET http://localhost:8000/devices

curl -X GET http://localhost:8000/groups

curl -X DELETE http://localhost:8000/devices/bike001

curl -X PUT http://localhost:8000/devices/bike001 -H 'Content-Type: application/json' -d '{"device_type": "BIKE","group_id": "02de8d82","secret_key": "my_secure_key"}'

curl -X POST http://localhost:8000/devices/bike001/command -H 'Content-Type: application/json' -d '{"command_type": "LOCK","value": "true"}'

curl -X POST http://localhost:8000/devices/bike001/status -H "Content-Type: application/json" -d '{"status":"OFFLINE","reason":"force shutdown"}'